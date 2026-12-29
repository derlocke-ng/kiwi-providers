#!/usr/bin/env python3
"""A local account. Copy this folder, then change its name and the name in provider.yaml."""
import json
import sys


def answer(q):
    # Replace this with the login at your provider. Only kiwi-server keeps the token.
    if q["do"] == "sign_in":
        name = q["args"]["name"]
        return {"ok": {"token": {"name": name}}}
    if q["do"] == "account":
        if not q.get("token", {}).get("name"):
            return {"error": {"kind": "sign-in", "text": "Sign in first."}}
        return {"ok": {"name": q["token"]["name"]}}
    # Add a whole group here, test it, then put its name in can.
    return {"error": {"kind": "not-able", "text": "This provider only has local accounts."}}


if __name__ == "__main__":
    try:
        print(json.dumps(answer(json.loads(sys.stdin.readline()))))
    except (ValueError, KeyError, TypeError, AttributeError):
        print(json.dumps({"error": {"kind": "refused", "text": "Check the question and its arguments."}}))
