"""Atomic JSON persistence and shared preset validation."""

import json
import math
import os
import re
import time
import datetime
import uuid

from .claiming import validate_valuable_rt_settings
from .farm_accounts import invalid_farm_accounts
from .fast_setup import validate_fast_setup_settings
from .key_limit import validate_key_limit_settings
from .perk_upgrade import validate_perk10_settings
from .spheres import SPHERE_GAME_KINDS, SPHERE_GAME_MAX_USES


US_BATCH_MAX = 100  # Mudae takes at most this many saved rolls in one $us

_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$")


def _normalize_clock(value):
    """Return HH:MM for legacy integer hours, or the HH:MM / HH:MM:SS clock text."""
    if isinstance(value, bool):
        raise ValueError
    if isinstance(value, int):
        if not 0 <= value <= 23:
            raise ValueError
        return "{:02d}:00".format(value)
    text = str(value or "").strip()
    if text.isdigit():
        hour = int(text)
        if not 0 <= hour <= 23:
            raise ValueError
        return "{:02d}:00".format(hour)
    if not _TIME_RE.match(text):
        raise ValueError
    return text


def clock_seconds(value):
    """Seconds after midnight for a legacy hour or HH:MM / HH:MM:SS text."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return (value % 24) * 3600
    match = re.fullmatch(r"\s*(\d{1,2})(?::(\d{2}))?(?::(\d{2}))?\s*", str(value or ""))
    if not match:
        return 0
    return (
        (int(match.group(1)) % 24) * 3600
        + min(59, int(match.group(2) or 0)) * 60
        + min(59, int(match.group(3) or 0))
    )


def seconds_until_window_end(start_value, end_value, now):
    """Seconds until a daily window ends, or None when ``now`` is outside it."""
    start = clock_seconds(start_value)
    end = clock_seconds(end_value)
    current = now.hour * 3600 + now.minute * 60 + now.second
    inside = start <= current < end if start <= end else current >= start or current < end
    if not inside:
        return None
    wake = now.replace(hour=end // 3600, minute=(end % 3600) // 60, second=end % 60, microsecond=0)
    if wake <= now:
        wake += datetime.timedelta(days=1)
    return (wake - now).total_seconds()


def _pause(seconds):
    """Wait between file retries; tests replace this, never the shared time.sleep."""
    time.sleep(seconds)


_READ_ATTEMPTS = 4


def read_json_file(path):
    """Read a JSON file, riding out the moment a save swaps it in.

    On Windows a reader can be refused while another program holds the file, or see it missing for an
    instant during a save; try a few times before giving up."""
    for attempt in range(_READ_ATTEMPTS):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return json.load(handle)
        except (PermissionError, FileNotFoundError, ValueError):
            if attempt == _READ_ATTEMPTS - 1:
                raise
            _pause(0.05 * (attempt + 1))


def load_json(path, default=None):
    if not os.path.exists(path):
        return {} if default is None else default
    return read_json_file(path)


def _create_temp_file(directory):
    """Create a private temp file beside the target, trying once per name.

    ``tempfile.mkstemp`` treats a refused creation as a name clash on Windows and retries thousands of
    times, so a folder the user cannot write to (an install in Program Files) froze the app for minutes.
    Here only a real name clash is retried; a refusal raises at once."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    for _ in range(100):
        temp_path = os.path.join(directory, ".mudae-{}.tmp".format(uuid.uuid4().hex[:12]))
        try:
            return os.open(temp_path, flags, 0o600), temp_path
        except FileExistsError:
            continue
    raise FileExistsError("Could not find a free temporary file name in {}".format(directory))


_REPLACE_ATTEMPTS = 10
_REPLACE_RETRY_SECONDS = 0.1


def _replace_with_retry(source, destination):
    """``os.replace`` that waits out a short sharing lock on Windows.

    A running bot reading presets.json, an antivirus scan or the search indexer keeps the file open
    without delete sharing for a moment, and the rename fails with WinError 5. Try again for about a
    second before giving up."""
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            _pause(_REPLACE_RETRY_SECONDS)


def atomic_write_json(path, data, indent=4):
    """Write JSON beside its destination, fsync it, then atomically replace."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = _create_temp_file(directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, indent=indent, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(temp_path, path)
    except Exception:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise


def parse_scheduled_times(values):
    if isinstance(values, str):
        values = [part.strip() for part in values.split(",") if part.strip()]
    result = []
    errors = []
    for value in values or []:
        value = str(value).strip()
        if not _TIME_RE.match(value):
            errors.append("Invalid scheduled time {!r}; use HH:MM or HH:MM:SS (00:00-23:59:59).".format(value))
        elif value not in result:
            result.append(value)
    return result, errors


def parse_dk_schedule_time(value):
    """Normalize optional local daily Auto $dk times, comma-separated ("06:00, 18:30")."""
    if not isinstance(value, str):
        return None, ["dk_schedule_time must be text in HH:MM format."]
    if not value.strip():
        return "", []
    parts = [part.strip() for part in value.split(",")]
    if not all(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", part) for part in parts):
        return None, ["dk_schedule_time must be empty or valid 24-hour HH:MM times separated by commas."]
    return ", ".join(sorted(set(parts))), []


DK_SCHEDULE_UTC_OFFSET_LIMIT = 14 * 60


def dk_schedule_utc_offset(data):
    """The user's UTC offset in minutes for the Auto $dk times, or None for the machine's clock."""
    value = data.get("dk_schedule_utc_offset")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if abs(value) > DK_SCHEDULE_UTC_OFFSET_LIMIT:
        return None
    return value


def parse_inactive_hours(value):
    if isinstance(value, str):
        result = []
        errors = []
        for part in [item.strip() for item in value.split(",") if item.strip()]:
            if "-" not in part:
                errors.append("Invalid inactive-hours window {!r}; use START-END.".format(part))
                continue
            start, end = [item.strip() for item in part.split("-", 1)]
            try:
                start_clock, end_clock = _normalize_clock(start), _normalize_clock(end)
            except ValueError:
                errors.append("Invalid inactive-hours window {!r}.".format(part))
                continue
            if start_clock == end_clock:
                errors.append("Inactive hours must use distinct start and end times: {!r}.".format(part))
                continue
            result.append([start_clock, end_clock])
        return result, errors

    result = []
    errors = []
    for item in value or []:
        if isinstance(item, str):
            # The Android list view stores each window as one text item.
            text = item.strip()
            if not text.startswith("["):
                windows, window_errors = parse_inactive_hours(text)
                result.extend(windows)
                errors.extend(window_errors)
                continue
            try:
                item = json.loads(text)
            except ValueError:
                pass
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            errors.append("Invalid inactive-hours entry: {!r}.".format(item))
            continue
        try:
            start_clock, end_clock = _normalize_clock(item[0]), _normalize_clock(item[1])
        except (TypeError, ValueError):
            errors.append("Invalid inactive-hours entry: {!r}.".format(item))
            continue
        if start_clock == end_clock:
            errors.append("Inactive hours must use distinct hours from 0 to 23: {!r}.".format(item))
            continue
        result.append([start_clock, end_clock])
    return result, errors


def validate_preset(data, resolved_token=None, require_runtime=True):
    """Return validation errors, optionally allowing an incomplete editor draft."""
    errors = []
    _, dk_schedule_errors = parse_dk_schedule_time(data.get("dk_schedule_time", ""))
    errors.extend(dk_schedule_errors)
    offset = data.get("dk_schedule_utc_offset")
    if offset is not None and dk_schedule_utc_offset(data) is None:
        errors.append("dk_schedule_utc_offset must be whole minutes between -840 and 840.")
    loot_mode = data.get("loot_mode", "off")
    if loot_mode not in ("off", "kl", "scrap"):
        errors.append("Loot mode must be off, kl, or scrap.")
    errors.extend(validate_key_limit_settings(data))
    errors.extend(validate_fast_setup_settings(data))
    errors.extend(validate_perk10_settings(data))
    errors.extend(validate_valuable_rt_settings(data))
    if not isinstance(data.get("auto_perk10", False), bool):
        errors.append("Automatic perk 10 upgrade must be on or off.")

    def setting_int(key, default, minimum):
        value = data.get(key, default)
        if isinstance(value, bool) or not re.fullmatch(r"[0-9]+", str(value).strip()):
            errors.append("{} must be an integer >= {}.".format(key, minimum))
            return None
        try:
            result = int(str(value).strip())
        except ValueError:
            errors.append("{} must be an integer >= {}.".format(key, minimum))
            return None
        if result < minimum:
            errors.append("{} must be an integer >= {}.".format(key, minimum))
            return None
        return result

    setting_int("perk10_now_round", 0, 0)

    slash_limit = setting_int("slash_claim_limit", 0, 0)
    setting_int("slash_claim_window_minutes", 180, 1)
    us_batch = setting_int("us_batch_size", US_BATCH_MAX, 1)
    if us_batch is not None and us_batch > US_BATCH_MAX:
        errors.append("us_batch_size cannot be more than {} (Mudae's limit for one $us).".format(US_BATCH_MAX))
    for kind in SPHERE_GAME_KINDS:
        wait_key = "{}_wait_count".format(kind)
        wait_count = setting_int(wait_key, SPHERE_GAME_MAX_USES, 1)
        if wait_count is not None and wait_count > SPHERE_GAME_MAX_USES:
            errors.append("{} cannot be more than {}.".format(wait_key, SPHERE_GAME_MAX_USES))
    if slash_limit and not isinstance(data.get("slash_claim_target", ""), str):
        errors.append("Slash-to-text character target must be text.")
    elif slash_limit and not data.get("slash_claim_target", "").strip():
        errors.append("Slash-to-text character target is required when the claim limit is above zero.")

    if loot_mode in ("kl", "scrap"):
        if loot_mode == "kl":
            setting_int("kl_amount", 1000, 1)
            setting_int("kl_arlp_every", 0, 0)
        else:
            setting_int("scrap_amount", 500000000, 1)
            target = data.get("scrap_target_id", "")
            if not isinstance(target, str) or not re.fullmatch(r"[0-9]+", target.strip()) or not target.strip().lstrip("0"):
                errors.append("Scrap target must be a positive numeric Discord user ID.")
        cooldowns = {}
        for key, default in (("loot_min_cooldown", 30), ("loot_max_cooldown", 40)):
            value = data.get(key, default)
            try:
                if isinstance(value, bool):
                    raise ValueError
                parsed = float(value)
                if not math.isfinite(parsed) or parsed < 1:
                    raise ValueError
                cooldowns[key] = parsed
            except (TypeError, ValueError, OverflowError):
                errors.append("{} must be a finite number >= 1.".format(key))
        if len(cooldowns) == 2 and cooldowns["loot_max_cooldown"] < cooldowns["loot_min_cooldown"]:
            errors.append("Maximum loot cooldown must be >= minimum loot cooldown.")
    token = resolved_token if resolved_token is not None else data.get("token")
    token_values = token if isinstance(token, (list, tuple)) else [token]
    if require_runtime and not any(str(item or "").strip() for item in token_values):
        errors.append("Discord token is required.")
    for key, label in (("prefix", "Bot command prefix"), ("mudae_prefix", "Mudae prefix"), ("roll_command", "Roll command")):
        if not str(data.get(key, "")).strip():
            errors.append("{} is required.".format(label))
    channel_id = data.get("channel_id")
    if require_runtime or channel_id not in (None, ""):
        try:
            channel_id = int(channel_id or 0)
            if channel_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            errors.append("Discord Channel ID must be a positive number.")
    command_channel = data.get("command_channel_id")
    if command_channel not in (None, ""):
        try:
            if int(command_channel) <= 0:
                raise ValueError
        except (TypeError, ValueError):
            errors.append("Command Channel ID must be empty or a positive number.")
    forcedivorce_channel = data.get("forcedivorce_channel_id")
    if forcedivorce_channel not in (None, ""):
        try:
            if int(forcedivorce_channel) <= 0:
                raise ValueError
        except (TypeError, ValueError):
            errors.append("Forcedivorce Channel ID must be empty or a positive number.")
    main_account_id = data.get("main_account_id")
    if main_account_id not in (None, ""):
        try:
            if int(main_account_id) <= 0:
                raise ValueError
        except (TypeError, ValueError):
            errors.append("Main Account ID must be empty or a positive number.")
    webhook_url = str(data.get("webhook_url", "") or "").strip()
    if webhook_url and not re.match(r"^https://(?:canary\.|ptb\.)?discord(?:app)?\.com/api/webhooks/", webhook_url):
        errors.append("Remote Log Webhook URL must be a Discord HTTPS webhook URL.")
    allowed_webhook_types = {"ALL", "ERROR", "WARN", "CLAIM", "KAKERA", "INFO", "CHECK", "RESET", "DEBUG"}
    invalid_webhook_types = [
        item for item in (data.get("webhook_log_types") or [])
        if str(item).strip().upper() not in allowed_webhook_types
    ]
    if invalid_webhook_types:
        errors.append("Unknown webhook log type(s): {}.".format(", ".join(map(str, invalid_webhook_types))))
    allowed_debug_categories = {"all", "claim", "kakera", "roll", "status", "sphere", "coordination", "other"}
    invalid_debug_categories = [
        item for item in (data.get("debug_log_categories") or [])
        if str(item).strip().casefold() not in allowed_debug_categories
    ]
    if invalid_debug_categories:
        errors.append("Unknown Expert Log category/categories: {}.".format(", ".join(map(str, invalid_debug_categories))))
    for key, label in (("snipe_channels", "Snipe"), ("kakera_snipe_channels", "Kakera snipe")):
        for channel in data.get(key, []) or []:
            try:
                if int(channel) <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                errors.append("{} Channel ID {!r} must be a positive number.".format(label, channel))

    farm_enabled = bool(data.get("farm_character_enabled", False))
    farm_characters = [
        str(item or "").strip()
        for item in (data.get("farm_characters") or [])
        if str(item or "").strip()
    ]
    if str(data.get("farm_character", "") or "").strip():
        farm_characters.insert(0, str(data.get("farm_character")).strip())
    farm_after_claim = bool(data.get("farm_forcedivorce_after_claim", False))
    farm_after_other_claim = bool(data.get("farm_forcedivorce_after_other_claim", False))
    farm_before_roll = bool(data.get(
        "farm_forcedivorce_before_roll",
        farm_enabled and not farm_after_claim and not farm_after_other_claim,
    ))
    if farm_enabled and not farm_characters:
        errors.append("At least one Kakera Farm Character is required when the farming loop is enabled.")
    if farm_after_claim and not farm_enabled:
        errors.append("Forcedivorce After Verified Claim requires the Kakera Farming Loop.")
    if farm_after_other_claim and not farm_enabled:
        errors.append("Forcedivorce After Another Account Claim requires the Kakera Farming Loop.")
    if farm_before_roll and not farm_enabled:
        errors.append("Forcedivorce Before Rolling requires the Kakera Farming Loop.")
    if farm_enabled and not (farm_before_roll or farm_after_claim or farm_after_other_claim):
        errors.append("Kakera Farming Loop requires at least one forcedivorce timing option.")
    # "Accounts that farm": accounts in token order (1 = the first token); empty means the first.
    invalid_farm_entries = invalid_farm_accounts(data.get("farm_accounts"))
    if invalid_farm_entries:
        errors.append("Accounts that farm must list accounts (1 = first token, 2 = second token, ...), not {}.".format(
            ", ".join(repr(item) for item in invalid_farm_entries)))

    non_negative = [
        "min_kakera", "delay_seconds", "start_delay", "roll_speed", "snipe_delay",
        "series_snipe_delay", "kakera_snipe_threshold", "kakera_reaction_snipe_delay",
        "humanization_window_minutes", "humanization_inactivity_seconds", "reactive_snipe_delay",
        "auto_us_limit", "auto_rolls_limit", "panic_roll_minutes", "auto_divorce_max_kakera",
        "max_claim_rank", "max_like_rank", "hybrid_panic_instant_claim_min_kakera",
        "hybrid_panic_instant_claim_max_rank", "oh_unknown_explore_clicks", "auto_dk_min_power",
        "sphere_collect_any_last", "rt_min_kakera", "snipe_chat_delay_min", "snipe_chat_delay_max",
    ]
    for key in non_negative:
        if key in data and data[key] is not None:
            try:
                if float(data[key]) < 0:
                    errors.append("{} cannot be negative.".format(key))
            except (TypeError, ValueError):
                errors.append("{} must be numeric.".format(key))

    for key in ("claim_interval", "roll_interval", "max_dk_power"):
        try:
            if float(data.get(key, 0)) <= 0:
                errors.append("{} must be greater than zero.".format(key))
        except (TypeError, ValueError):
            errors.append("{} must be numeric.".format(key))

    server_reset_minute = data.get("server_reset_minute")
    if server_reset_minute is not None and str(server_reset_minute).strip() != "":
        try:
            val = int(server_reset_minute)
            if val < 0 or val > 59:
                errors.append("server_reset_minute must be an integer between 0 and 59, or left empty.")
        except (TypeError, ValueError):
            errors.append("server_reset_minute must be an integer between 0 and 59, or left empty.")

    try:
        if float(data.get("auto_dk_min_power", 0) or 0) > float(data.get("max_dk_power", 100)):
            errors.append("auto_dk_min_power cannot exceed max_dk_power.")
    except (TypeError, ValueError):
        pass

    try:
        if float(data.get("snipe_chat_delay_min", 2.0)) > float(data.get("snipe_chat_delay_max", 5.0)):
            errors.append("Snipe Chat Delay minimum cannot be greater than the maximum.")
    except (TypeError, ValueError):
        pass

    if data.get("kakera_filter_match_mode", "all") not in ("all", "any"):
        errors.append("Match selected filters must be All (all) or Any (any).")

    delay_range = data.get("reactive_kakera_delay_range", [0.3, 1.0])
    if not isinstance(delay_range, (list, tuple)) or len(delay_range) != 2:
        errors.append("Reactive Kakera delay must contain minimum and maximum values.")
    else:
        try:
            minimum, maximum = float(delay_range[0]), float(delay_range[1])
            if minimum < 0 or maximum < 0 or minimum > maximum:
                errors.append("Reactive Kakera delay must satisfy 0 <= minimum <= maximum.")
        except (TypeError, ValueError):
            errors.append("Reactive Kakera delay values must be numeric.")

    _, schedule_errors = parse_scheduled_times(data.get("scheduled_roll_times", []))
    _, inactive_errors = parse_inactive_hours(data.get("inactive_hours", []))
    errors.extend(schedule_errors)
    errors.extend(inactive_errors)

    for name, threshold in (data.get("kakera_power_thresholds") or {}).items():
        try:
            value = int(threshold)
            if value < 0 or value > int(data.get("max_dk_power", 100)):
                errors.append("Power threshold {} must be between 0 and max_dk_power.".format(name))
        except (TypeError, ValueError):
            errors.append("Power threshold {} must be an integer.".format(name))
    for round_data in data.get("claim_rounds_thresholds", []) or []:
        try:
            round_number = int(round_data.get("round", 0))
            if round_number <= 0:
                raise ValueError
        except (AttributeError, TypeError, ValueError):
            errors.append("Every dynamic claim round must have a positive round number.")
            continue
        for key in ("min_kakera", "max_claim_rank", "max_like_rank"):
            if key in round_data:
                try:
                    if int(round_data[key]) < 0:
                        raise ValueError
                except (TypeError, ValueError):
                    errors.append("Round {} {} must be a non-negative integer.".format(round_number, key))
    return errors
