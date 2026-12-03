"""Manage sign-in users from the command line (useful before the first admin exists).

Usage:
  python users.py list
  python users.py add someone@bank.com --role rm --name "Asha Verma"     (asks for the password)
  python users.py role someone@bank.com manager
  python users.py reset someone@bank.com                               (asks for a new password)
  python users.py disable someone@bank.com | enable someone@bank.com
"""
import argparse
import getpass
import sys

from engine.shared import auth


def _find(email):
    user = next((u for u in auth.list_users() if u["email"] == email.strip().lower()), None)
    if user is None:
        sys.exit(f"No user {email}")
    return user


def _password():
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat password: "):
        sys.exit("Passwords do not match.")
    return first


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["list", "add", "role", "reset", "disable", "enable"])
    parser.add_argument("email", nargs="?")
    parser.add_argument("value", nargs="?", help="the new role for `role`")
    parser.add_argument("--role", default="rm", choices=auth.ROLES)
    parser.add_argument("--name", default="")
    args = parser.parse_args()
    if args.command != "list" and not args.email:
        parser.error("this command needs an email")

    try:
        if args.command == "list":
            for u in auth.list_users():
                print(f"{u['id']:>3}  {u['email']:<36} {u['role']:<8} {'active' if u['active'] else 'disabled':<9}"
                      f"last sign-in {u['last_login'] or 'never'}")
        elif args.command == "add":
            user = auth.create_user(args.email, _password(), args.role, args.name)
            print(f"Created {user['email']} ({user['role']})")
        elif args.command == "role":
            auth.update_user(_find(args.email)["id"], role=args.value)
            print(f"{args.email} is now {args.value}")
        elif args.command == "reset":
            auth.update_user(_find(args.email)["id"], password=_password())
            print(f"Password changed; {args.email} was signed out everywhere")
        else:
            auth.update_user(_find(args.email)["id"], active=args.command == "enable")
            print(f"{args.email} {args.command}d")
    except auth.AuthError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
