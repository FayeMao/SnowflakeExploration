"""Settings from .env (see .env.example). Nothing here connects; executor.connect() does."""
from __future__ import annotations

import os
from dataclasses import dataclass

AUTH_MODES = ("keypair", "pat", "externalbrowser")


class ConfigError(RuntimeError):
    """A setting is missing or wrong. The message says which one."""


@dataclass(frozen=True)
class Settings:
    account: str
    user: str = "SNOWBENCH_RUNNER"
    role: str = "SNOWBENCH_ROLE"
    auth: str = "keypair"
    private_key_file: str | None = None
    private_key_password: str | None = None
    token: str | None = None
    database: str = "SNOWBENCH"
    schema: str = "RESULTS"
    control_warehouse: str = "SNOWBENCH_CTRL_WH"

    @classmethod
    def from_env(cls, env_file: str | None = ".env") -> Settings:
        """Read the environment, after loading env_file if it exists. Variables already set
        in the environment win over the file."""
        if env_file:
            from dotenv import load_dotenv
            load_dotenv(env_file)
        e = os.environ.get
        s = cls(
            account=e("SNOWFLAKE_ACCOUNT", ""),
            user=e("SNOWFLAKE_USER", "SNOWBENCH_RUNNER"),
            role=e("SNOWFLAKE_ROLE", "SNOWBENCH_ROLE"),
            auth=e("SNOWFLAKE_AUTH", "keypair").strip().lower(),
            private_key_file=e("SNOWFLAKE_PRIVATE_KEY_FILE") or None,
            private_key_password=e("SNOWFLAKE_PRIVATE_KEY_PASSWORD") or None,
            token=e("SNOWFLAKE_TOKEN") or None,
            database=e("SNOWBENCH_DATABASE", "SNOWBENCH"),
            schema=e("SNOWBENCH_SCHEMA", "RESULTS"),
            control_warehouse=e("SNOWBENCH_CONTROL_WAREHOUSE", "SNOWBENCH_CTRL_WH"),
        )
        s.validate()
        return s

    def validate(self) -> None:
        missing = [n for n, v in (("SNOWFLAKE_ACCOUNT", self.account),
                                  ("SNOWFLAKE_USER", self.user)) if not v]
        if missing:
            raise ConfigError(f"missing settings: {', '.join(missing)} (see .env.example)")
        if self.auth not in AUTH_MODES:
            raise ConfigError(f"unknown SNOWFLAKE_AUTH={self.auth!r}; use one of {', '.join(AUTH_MODES)}")
        if self.auth == "keypair":
            if not self.private_key_file:
                raise ConfigError("SNOWFLAKE_AUTH=keypair needs SNOWFLAKE_PRIVATE_KEY_FILE")
            if not os.path.isfile(os.path.expanduser(self.private_key_file)):
                raise ConfigError(f"SNOWFLAKE_PRIVATE_KEY_FILE not found: {self.private_key_file}")
        if self.auth == "pat" and not self.token:
            raise ConfigError("SNOWFLAKE_AUTH=pat needs SNOWFLAKE_TOKEN")

    def connect_kwargs(self, warehouse: str | None = None) -> dict:
        """Keyword arguments for snowflake.connector.connect()."""
        kw: dict = dict(account=self.account, user=self.user, role=self.role,
                        database=self.database, schema=self.schema, application="snowbench")
        if warehouse:
            kw["warehouse"] = warehouse
        if self.auth == "keypair":
            kw["private_key_file"] = self.private_key_file
            if self.private_key_password:
                kw["private_key_file_pwd"] = self.private_key_password
        elif self.auth == "pat":
            kw["authenticator"] = "PROGRAMMATIC_ACCESS_TOKEN"
            kw["token"] = self.token
        else:
            kw["authenticator"] = "externalbrowser"
        return kw
