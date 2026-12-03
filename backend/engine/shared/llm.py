"""One place where we talk to the model. It does 3 things:
1. cache (same prompt -> no new call, no cost)  <- this is how repeat runs get cheap
2. cost + time logging
3. stop if the event budget is used up
"""
import hashlib
import sqlite3
import threading
import time

from engine.shared import config, costlog

_db = sqlite3.connect(config.CACHE_DIR / "llm_cache.sqlite", check_same_thread=False)
_db_lock = threading.RLock()
_db.execute("create table if not exists calls (key text primary key, text text, in_tok int, out_tok int)")
_client = None
_warned = set()


def _cost(model, in_tok, out_tok):
    if model not in config.PRICES and model not in _warned:
        _warned.add(model)
        print(f"WARNING: no price for '{model}' in config.PRICES, cost log will show $0")
    price_in, price_out = config.PRICES.get(model, (0, 0))
    return in_tok / 1e6 * price_in + out_tok / 1e6 * price_out


def _call(model, system, prompt, max_tokens, json_mode=False):
    """Returns (text, input_tokens, output_tokens). The only provider-specific code.
    A reply cut off at max_tokens comes back as "" so callers treat it as no answer.
    json_mode asks the provider to guarantee syntactically valid JSON (OpenAI-compatible APIs only)."""
    global _client
    if config.PROVIDER == "openai":
        import openai
        if _client is None:
            # Gemini often answers 503 "high demand"; the SDK retries those with backoff
            _client = openai.OpenAI(max_retries=5, timeout=180)
        extra = {"reasoning_effort": config.REASONING_EFFORT} if config.REASONING_EFFORT else {}
        if json_mode:
            extra["response_format"] = {"type": "json_object"}
        messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        try:
            try:
                resp = _client.chat.completions.create(model=model, max_tokens=max_tokens,
                                                       messages=messages, **extra)
            except openai.BadRequestError:
                if not json_mode:
                    raise
                # some OpenAI-compatible endpoints reject response_format; the prompt still asks for JSON
                extra.pop("response_format")
                resp = _client.chat.completions.create(model=model, max_tokens=max_tokens,
                                                       messages=messages, **extra)
        except openai.RateLimitError as e:
            if "PerDay" in str(e) or "per day" in str(e):
                # retrying can't help until tomorrow, so stop like the $ cap does
                raise costlog.BudgetError(f"daily request quota for {model} is used up "
                                          f"(free tier). Cached steps still work.") from e
            raise
        u = resp.usage
        # Gemini leaves hidden "thinking" tokens out of completion_tokens but bills them as output
        out_tok = max(u.completion_tokens or 0, (u.total_tokens or 0) - (u.prompt_tokens or 0))
        cut = resp.choices[0].finish_reason == "length"
        return ("" if cut else resp.choices[0].message.content or ""), u.prompt_tokens, out_tok

    if _client is None:
        import anthropic          # imported late so tests work without the package/key
        _client = anthropic.Anthropic()
    resp = _client.messages.create(
        model=model, max_tokens=max_tokens, system=system,
        messages=[{"role": "user", "content": prompt}],
    )
    text = "".join(b.text for b in resp.content if b.type == "text")
    if getattr(resp, "stop_reason", "") == "max_tokens":
        text = ""
    return text, resp.usage.input_tokens, resp.usage.output_tokens


def ask(system, prompt, stage, event, person="", max_tokens=2500, model=None, json_mode=False):
    model = model or config.MODEL
    key = hashlib.sha256(f"{model}|{system}|{prompt}".encode()).hexdigest()

    with _db_lock:
        row = _db.execute("select text, in_tok, out_tok from calls where key=?", (key,)).fetchone()
    if row:
        costlog.log(event, stage, model, row[1], row[2], 0.0, 0.0, True, person)
        return row[0]

    costlog.check_budget(event)

    t0 = time.time()
    text, in_tok, out_tok = _call(model, system, prompt, max_tokens, json_mode)
    secs = time.time() - t0

    if text.strip():                 # never cache an empty or cut-off answer
        with _db_lock:
            _db.execute("insert or replace into calls values (?,?,?,?)", (key, text, in_tok, out_tok))
            _db.commit()
    costlog.log(event, stage, model, in_tok, out_tok, _cost(model, in_tok, out_tok), secs, False, person)
    return text


def _get_client():
    global _client
    if _client is None:
        if config.PROVIDER == "openai":
            import openai
            _client = openai.OpenAI(max_retries=5, timeout=180)
        else:
            import anthropic
            _client = anthropic.Anthropic()
    return _client


def _stream_call(model, system, prompt, max_tokens, usage):
    """Yields text pieces; fills usage with in/out tokens and cut=True if max_tokens was hit."""
    client = _get_client()
    if config.PROVIDER == "openai":
        import openai
        extra = {"reasoning_effort": config.REASONING_EFFORT} if config.REASONING_EFFORT else {}
        messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        try:
            try:
                resp = client.chat.completions.create(model=model, max_tokens=max_tokens, messages=messages,
                                                      stream=True, stream_options={"include_usage": True}, **extra)
            except openai.BadRequestError:
                resp = client.chat.completions.create(model=model, max_tokens=max_tokens, messages=messages,
                                                      stream=True, **extra)
        except openai.RateLimitError as e:
            if "PerDay" in str(e) or "per day" in str(e):
                raise costlog.BudgetError(f"daily request quota for {model} is used up "
                                          f"(free tier). Cached answers still work.") from e
            raise
        for chunk in resp:
            if chunk.usage:
                u = chunk.usage
                usage["in"] = u.prompt_tokens
                usage["out"] = max(u.completion_tokens or 0, (u.total_tokens or 0) - (u.prompt_tokens or 0))
            if chunk.choices:
                choice = chunk.choices[0]
                if choice.finish_reason == "length":
                    usage["cut"] = True
                if choice.delta and choice.delta.content:
                    yield choice.delta.content
        usage["done"] = True
        return

    with client.messages.stream(model=model, max_tokens=max_tokens, system=system,
                                messages=[{"role": "user", "content": prompt}]) as s:
        yield from s.text_stream
        final = s.get_final_message()
    usage.update(**{"in": final.usage.input_tokens, "out": final.usage.output_tokens,
                    "cut": final.stop_reason == "max_tokens", "done": True})


def stream(system, prompt, stage, event, person="", max_tokens=2500, model=None):
    """Like ask(), but yields the reply in pieces as it is generated. A cached reply comes in one piece."""
    model = model or config.MODEL
    key = hashlib.sha256(f"{model}|{system}|{prompt}".encode()).hexdigest()
    with _db_lock:
        row = _db.execute("select text, in_tok, out_tok from calls where key=?", (key,)).fetchone()
    if row:
        costlog.log(event, stage, model, row[1], row[2], 0.0, 0.0, True, person)
        yield row[0]
        return

    costlog.check_budget(event)
    t0, parts, usage = time.time(), [], {}
    try:
        for piece in _stream_call(model, system, prompt, max_tokens, usage):
            parts.append(piece)
            yield piece
    finally:                         # also runs if the browser disconnects mid-answer
        text = "".join(parts)
        # some endpoints send no usage in streams; ~4 characters per token is close enough for the log
        in_tok = usage.get("in") or len(system + prompt) // 4
        out_tok = usage.get("out") or len(text) // 4
        if text.strip() and usage.get("done") and not usage.get("cut"):
            with _db_lock:
                _db.execute("insert or replace into calls values (?,?,?,?)", (key, text, in_tok, out_tok))
                _db.commit()
        costlog.log(event, stage, model, in_tok, out_tok, _cost(model, in_tok, out_tok), time.time() - t0,
                    False, person)
