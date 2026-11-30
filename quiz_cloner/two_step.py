"""Finish an owner-approved Telegram QR login with Telegram's one-time SRP proof."""
import argparse
import asyncio
import getpass
import json
from pathlib import Path
import secrets
import time
from types import SimpleNamespace

from telethon import functions, password, types


ALGO = types.PasswordKdfAlgoSHA256SHA256PBKDF2HMACSHA512iter100000SHA256ModPow
REQUEST = "device-approval.json"
RESPONSE = "device-proof.json"


def write_private(path, data):
    temp = path.with_suffix(".tmp")
    try:
        with temp.open("w", encoding="utf-8") as out:
            temp.chmod(0o600)
            json.dump(data, out)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def make_proof(challenge, secret, owner):
    if challenge["owner"] != owner or time.time() >= challenge["expires"]:
        raise ValueError("The request is for a different owner or has expired.")
    params = challenge["params"]
    algo = ALGO(bytes.fromhex(params["salt1"]), bytes.fromhex(params["salt2"]), int(params["g"]), bytes.fromhex(params["p"]))
    request = SimpleNamespace(current_algo=algo,srp_id=int(params["id"]),srp_B=bytes.fromhex(params["b"]))
    proof = password.compute_check(request, secret)
    return {"request":challenge["request"], "A":proof.A.hex(), "M1":proof.M1.hex()}


async def complete(client, owner, state, notify):
    config = await client(functions.account.GetPasswordRequest())
    algo = config.current_algo
    if not isinstance(algo, ALGO):
        raise ValueError("Unsupported Telegram two-step configuration.")
    challenge_file = state / REQUEST
    proof_file = state / RESPONSE
    nonce = secrets.token_hex(16)
    params = {"salt1":algo.salt1.hex(), "salt2":algo.salt2.hex(), "g":algo.g, "p":algo.p.hex(),
              "id":config.srp_id, "b":config.srp_B.hex()}
    ttl = 180
    proof_file.unlink(missing_ok=True)
    write_private(challenge_file, {"request":nonce,"owner":owner,"expires":int(time.time())+ttl,"params":params})
    try:
        await notify("Device approved. Waiting for the owner's two-step verification. Keep this login open.")
        deadline = asyncio.get_running_loop().time()+ttl
        while asyncio.get_running_loop().time() < deadline:
            if proof_file.is_file():
                try:
                    data = json.loads(proof_file.read_text())
                except (FileNotFoundError, json.JSONDecodeError):
                    data = {}
                if data.get("request") == nonce:
                    a, m1 = bytes.fromhex(data["A"]), bytes.fromhex(data["M1"])
                    if len(a) != 256 or len(m1) != 32:
                        raise ValueError("Invalid Telegram proof.")
                    check = types.InputCheckPasswordSRP(config.srp_id, a, m1)
                    auth = await client(functions.auth.CheckPasswordRequest(check))
                    return auth.user
            await asyncio.sleep(1)
        raise asyncio.TimeoutError
    finally:
        challenge_file.unlink(missing_ok=True)
        proof_file.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Approve a pending Telegram device login in your private terminal.")
    parser.add_argument("--state",type=Path,required=True)
    parser.add_argument("--owner",type=int,required=True)
    args = parser.parse_args()
    challenge = json.loads((args.state / REQUEST).read_text())
    proof = make_proof(challenge, getpass.getpass("Telegram two-step password (hidden): "),args.owner)
    write_private(args.state / RESPONSE, proof)
    print("One-time response submitted. Check the owner’s bot chat.")
