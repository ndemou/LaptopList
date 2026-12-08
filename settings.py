"""Read workspace-specific paths and email domains from a local settings file."""
import json
import os
import re
from pathlib import Path

DEFAULT_DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home()/".local/share"))/"LaptopList"
CONFIG_PATH = Path(os.environ.get("LAPTOPLIST_CONFIG", DEFAULT_DATA_DIR/"settings.local.json")).expanduser()
CONFIG = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig")) if CONFIG_PATH.is_file() else {}
DATA_DIR = Path(CONFIG.get("data_dir", DEFAULT_DATA_DIR)).expanduser()

UPN_DOMAINS = CONFIG.get("upn_domains", {"GR": "gr.example", "BG": "bg.example"})
EXTRA_EMAIL_DOMAIN = CONFIG.get("extra_email_domain", "mail.example")
DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", re.I)
if set(UPN_DOMAINS) != {"GR","BG"} or any(
    not isinstance(domain,str) or not DOMAIN.fullmatch(domain)
    for domain in (*UPN_DOMAINS.values(),EXTRA_EMAIL_DOMAIN)
):
    raise ValueError("Configure one valid UPN domain per country and one contact email domain.")
UPN_DOMAINS = {country:domain.lower() for country,domain in UPN_DOMAINS.items()}
EXTRA_EMAIL_DOMAIN = EXTRA_EMAIL_DOMAIN.lower()
COUNTRIES_BY_DOMAIN = {domain:country for country,domain in UPN_DOMAINS.items()}
if len(COUNTRIES_BY_DOMAIN) != len(UPN_DOMAINS):
    raise ValueError("Each country needs a distinct UPN domain.")


def address_domain(value):
    match = re.fullmatch(r"[^@\s,;<>]+@([^@\s,;<>]+)", value or "")
    return match[1].lower() if match else ""


def country_for_upn(value):
    return COUNTRIES_BY_DOMAIN.get(address_domain(value), "")


ADDRESS = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+")
EXCEPTIONS = CONFIG.get("name_rule_exceptions", [])
if not isinstance(EXCEPTIONS, list) or not all(isinstance(upn, str) and ADDRESS.fullmatch(upn) for upn in EXCEPTIONS):
    raise ValueError("name_rule_exceptions must be a list of UPN addresses.")
NAME_RULE_EXCEPTIONS = frozenset(upn.casefold() for upn in EXCEPTIONS)
