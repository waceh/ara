"""Resolve credential references (keychain:<service>/<account>, env:<VAR>). Never store plaintext."""

from __future__ import annotations

import os


class SecretError(Exception):
    pass


def resolve(ref: str | None) -> str | None:
    if ref is None:
        return None
    if ref.startswith("env:"):
        value = os.environ.get(ref[4:])
        if not value:
            raise SecretError(f"environment variable {ref[4:]} is not set")
        return value
    if ref.startswith("keychain:"):
        import keyring

        service, _, account = ref[len("keychain:"):].partition("/")
        value = keyring.get_password(service, account)
        if not value:
            raise SecretError(f"no keychain entry for service={service} account={account}")
        return value
    raise SecretError(f"unsupported secret reference: {ref}")


def store_keychain(service: str, account: str, value: str) -> str:
    import keyring

    keyring.set_password(service, account, value)
    return f"keychain:{service}/{account}"
