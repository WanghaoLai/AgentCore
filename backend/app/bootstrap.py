"""Explicit first-owner setup for a local developer installation."""

import argparse
import asyncio
import getpass
import os
import secrets

from sqlalchemy import func, select

from app.auth import hash_password
from app.db.async_engine import create_engine, session_factory
from app.db.schema import Membership, Tenant, User
from app.db.settings import DatabaseSettings
from app.settings import Settings


async def bootstrap(email, password):
    engine = create_engine(DatabaseSettings())
    try:
        async with session_factory(engine)() as db:
            if await db.scalar(select(func.count()).select_from(User)):
                raise RuntimeError(
                    "Users already exist; refusing to overwrite credentials"
                )
            tenant = Tenant(name="本地开发空间", slug="local")
            user = User(
                email=email.strip().lower(),
                display_name="开发者",
                password_hash=await hash_password(password),
            )
            db.add_all([tenant, user])
            await db.flush()
            db.add(Membership(tenant_id=tenant.id, user_id=user.id, role_code="owner"))
            await db.commit()
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", default="developer@agentcore.local")
    parser.add_argument("--generate-password", action="store_true")
    args = parser.parse_args()
    password = (
        secrets.token_urlsafe(24)
        if args.generate_password
        else getpass.getpass("New owner password (12–128 characters): ")
    )
    if not 12 <= len(password) <= 128:
        parser.exit(1, "Password must contain 12–128 characters\n")
    settings = Settings()
    settings.signing_key()
    path = settings.data_dir / "bootstrap-admin.txt"
    descriptor = None
    try:
        # Reserve private output before committing the user so generated credentials cannot be lost.
        if args.generate_password:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        asyncio.run(bootstrap(args.email, password))
        if descriptor is not None:
            with os.fdopen(descriptor, "w") as handle:
                descriptor = None
                handle.write(f"Email: {args.email}\nPassword: {password}\n")
        print(
            "Local owner created. Generated credentials are in .local/bootstrap-admin.txt."
            if args.generate_password
            else "Local owner created."
        )
    except Exception:  # noqa: BLE001 - Do not display DB exceptions or password-bearing parameters.
        if descriptor is not None:
            os.close(descriptor)
            path.unlink(missing_ok=True)
        parser.exit(
            1,
            "Owner setup failed; check migration, configuration, or existing users/output file\n",
        )


if __name__ == "__main__":
    main()
