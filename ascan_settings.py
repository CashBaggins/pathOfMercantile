"""Desktop settings. The laptop runs its staged standalone OCR script."""
import json
from functools import lru_cache
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent
PROFILE = ROOT / "leagues" / "conquerors-of-wraeclast"
PRESETS = {"starter": "trade_config.json", "alchemy": "trade_config.alchemy.json",
           "alchemy-capped": "trade_config.alchemy-capped.json",
           "vaal": "trade_config.vaal.json"}
LEGACY_WALLET_CATEGORIES = ("Currency", "Abyss", "Forgemarks", "Ritual", "Verisium")
WALLET_CATEGORIES = LEGACY_WALLET_CATEGORIES + (
    "Breach", "Idols", "Essences", "Runes", "Delirium", "Expedition", "Fragments", "SoulCores",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="POM_")
    processing_root: Path = Path("P:/")
    archive_share: Path = Path(r"\\DXP4800PLUS-BAG\python_projects\path-of-mercantile-archive")
    client_log: Path = Path(r"C:\Program Files (x86)\Steam\steamapps\common\Path of Exile 2\logs\Client.txt")
    # Paired launcher overrides are process-local.
    profile: Path | None = None
    shared: Path | None = None
    session: str | None = None

    @model_validator(mode="after")
    def validate_paths(self):
        if not self.processing_root.is_absolute():
            raise ValueError("POM_PROCESSING_ROOT must be an absolute path")
        if (self.profile is None) != (self.shared is None):
            raise ValueError("Set both launcher paths or neither")
        if self.profile is not None:
            if self.profile != PROFILE or self.shared != self.league_share:
                raise ValueError("Launcher paths do not match the configured league and processing root")
        return self

    @property
    def league_share(self):
        return self.processing_root / "leagues" / PROFILE.name

    @property
    def active_share(self):
        return self.shared or self.processing_root

    @property
    def log_dir(self):
        return self.profile / "live" if self.profile else Path(".")


@lru_cache
def get_settings():
    return Settings()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def verify_league(profile, share):
    local = read_json(profile / "league.json")
    remote = read_json(share / "league.json")
    for key in ("league", "start_utc", "end_utc"):
        if local[key] != remote[key]:
            raise ValueError(f"League mismatch ({key}) at {share}. Check the processing root.")
    return local


def expected_pairs(config):
    if "trade_limits" in config:
        limits = config["trade_limits"]
        if (not isinstance(limits, dict) or set(limits) != {"max_gold", "max_divines"}
                or any(type(v) is not int or v < 0 for v in limits.values()) or not limits["max_gold"]):
            raise ValueError("Trade limits require a positive gold cap and a nonnegative Divine cap.")
    pairs = set()
    for session in config["trade_sessions"]:
        base = session["base_currency"]
        for target in session["target_currencies"]:
            if not all(isinstance(x, str) and x.strip() for x in (base, target)) or base == target:
                raise ValueError("Invalid currency pair")
            if (base, target) in pairs:
                raise ValueError(f"Duplicate pair {base} / {target}")
            pairs.add((base, target))
    if not pairs:
        raise ValueError("Empty scan checklist")
    return pairs


def matches_run(record, state, session):
    return bool(session and record.get("session") == state.get("session") == session
                and type(record.get("scan_id")) is int
                and record["scan_id"] == state.get("last_scan_id"))
