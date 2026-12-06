import sys
import asyncio
import discord
from discord.ext import commands
import re
import unicodedata
import json
import threading
import datetime
from datetime import timezone
import logging
import time
import random
import os
import requests
import subprocess
import traceback
import hashlib
import tempfile
import shutil
from typing import Tuple


_DK_SCHEDULE_TIME = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


def parse_dk_schedule_time(value):
    """Return the normalized daily DK times ("06:00, 18:30"), or None if malformed."""
    if not isinstance(value, str):
        return None
    parts = [part.strip() for part in value.split(",")]
    if not value.strip() or not all(_DK_SCHEDULE_TIME.fullmatch(part) for part in parts):
        return None
    return ", ".join(sorted(set(parts)))


def _dk_schedule_minutes(normalized):
    return [(int(part[:2]) * 60 + int(part[3:]), part) for part in normalized.split(", ")]


def scheduled_dk_window_if_due(schedule, local_now, last_window=None):
    """Return the window of the latest schedule time passed today when not already used."""
    normalized = parse_dk_schedule_time(schedule)
    if normalized is None:
        return None
    now_minute = local_now.hour * 60 + local_now.minute
    passed = [part for minute, part in _dk_schedule_minutes(normalized) if minute <= now_minute]
    if not passed:
        return None
    window = (local_now.date(), passed[-1])
    return None if window == last_window else window


def next_dk_schedule_at(schedule, local_now):
    """Return the next local datetime at which one of the daily DK times is due."""
    normalized = parse_dk_schedule_time(schedule)
    if normalized is None:
        return None
    upcoming = []
    for minute, _part in _dk_schedule_minutes(normalized):
        due = local_now.replace(hour=minute // 60, minute=minute % 60, second=0, microsecond=0)
        if due <= local_now:
            due += datetime.timedelta(days=1)
        upcoming.append(due)
    return min(upcoming)


def _recover_interrupted_source_update(base_path):
    """Pure-stdlib crash recovery executed before any core packages are imported."""
    journal_path = os.path.join(base_path, "update_journal.json")
    if not os.path.isfile(journal_path):
        return
    lock_path = os.path.join(base_path, "update_transaction.lock")
    fd = None
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR)
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, IOError):
        if fd is not None:
            try: os.close(fd)
            except OSError: pass
            fd = None
        for _ in range(20):
            time.sleep(0.5)
            if not os.path.isfile(journal_path):
                return
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_RDWR)
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (OSError, IOError):
                if fd is not None:
                    try: os.close(fd)
                    except OSError: pass
                    fd = None
        else:
            sys.exit("An update transaction is currently in progress. Exiting to prevent corruption.")

    restored_bot = False
    try:
        if not os.path.isfile(journal_path):
            return
        try:
            with open(journal_path, "r", encoding="utf-8") as h:
                j = json.load(h)
        except Exception as e:
            sys.exit(f"Update recovery failed: corrupt update journal {journal_path!r}: {e}")

        b_dir = j.get("backup_dir")
        if not b_dir or not os.path.isdir(b_dir):
            sys.exit(f"Update recovery failed: backup directory {b_dir!r} is missing.")

        errors = False
        restored_files = []
        for rel in reversed(j.get("replaced", [])):
            dst = os.path.join(base_path, rel)
            src = os.path.join(b_dir, rel)
            if os.path.isfile(src):
                try:
                    shutil.copyfile(src, dst)
                    restored_files.append(rel)
                except OSError:
                    errors = True
            else:
                errors = True
        for rel in j.get("created", []):
            dst = os.path.join(base_path, rel)
            if os.path.exists(dst):
                try:
                    os.remove(dst)
                except OSError:
                    errors = True

        if errors:
            sys.exit(f"Update recovery failed: could not restore all files from {b_dir!r}.")

        try:
            os.remove(journal_path)
        except OSError:
            sys.exit(f"Update recovery failed: could not remove journal {journal_path!r}.")

        shutil.rmtree(b_dir, ignore_errors=True)
        if any(rel.replace("\\", "/") == "mudae_bot.py" for rel in restored_files):
            restored_bot = True
    finally:
        if fd is not None:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
            except OSError:
                pass

    if restored_bot:
        os.execv(sys.executable, [sys.executable] + sys.argv)
_recover_interrupted_source_update(os.path.dirname(os.path.abspath(__file__)))
def _bootstrap_modular_core():
    """Bridge legacy two-file updaters to the first modular release."""
    base_path = os.path.dirname(os.path.abspath(__file__))
    manifest_response = requests.get(
        "https://raw.githubusercontent.com/misutesu-desu/MudaRemote/refs/heads/main/version.json",
        timeout=15,
    )
    manifest_response.raise_for_status()
    entries = list(manifest_response.json().get("source_files", []))
    required = {
        "mudae_bot.py", "mudae_preset_editor.py", "mudae_core/__init__.py",
        "mudae_core/claiming.py", "mudae_core/config.py", "mudae_core/coordinator.py",
        "mudae_core/kakera.py", "mudae_core/runtime.py", "mudae_core/secrets.py",
        "mudae_core/status.py", "mudae_core/spheres.py", "mudae_core/filters.py",
        "mudae_core/webhooks.py", "mudae_core/updater.py", "mudae_core/versioning.py",
    }
    if not required.issubset({entry.get("path") for entry in entries}):
        raise RuntimeError("The modular core manifest is incomplete.")

    stage_dir = tempfile.mkdtemp(prefix="mudae-bootstrap-", dir=base_path)
    try:
        for entry in entries:
            relative_path = os.path.normpath(str(entry["path"]).replace("/", os.sep))
            if os.path.isabs(relative_path) or os.pardir in relative_path.split(os.sep):
                raise RuntimeError("Unsafe source path in update manifest.")
            if relative_path.replace("\\", "/").casefold() == "presets.json":
                raise RuntimeError("Bootstrap manifest may not replace presets.json.")
            content_response = requests.get(entry["url"], timeout=30)
            content_response.raise_for_status()
            content = content_response.content
            if hashlib.sha256(content).hexdigest().lower() != str(entry.get("sha256", "")).lower():
                raise RuntimeError("Core checksum verification failed for {}.".format(relative_path))
            staged_path = os.path.join(stage_dir, relative_path)
            os.makedirs(os.path.dirname(staged_path), exist_ok=True)
            with open(staged_path, "wb") as handle:
                handle.write(content)
        backup_dir = tempfile.mkdtemp(prefix="mudae-bootstrap-backup-", dir=base_path)
        replaced = []
        try:
            for entry in entries:
                relative_path = os.path.normpath(str(entry["path"]).replace("/", os.sep))
                destination = os.path.join(base_path, relative_path)
                backup = os.path.join(backup_dir, relative_path)
                os.makedirs(os.path.dirname(destination), exist_ok=True)
                if os.path.exists(destination):
                    os.makedirs(os.path.dirname(backup), exist_ok=True)
                    shutil.copy2(destination, backup)
                os.replace(os.path.join(stage_dir, relative_path), destination)
                replaced.append(relative_path)
        except Exception:
            rollback_errors = []
            for relative_path in reversed(replaced):
                destination = os.path.join(base_path, relative_path)
                backup = os.path.join(backup_dir, relative_path)
                try:
                    if os.path.exists(backup):
                        shutil.copyfile(backup, destination)
                    elif os.path.exists(destination):
                        os.remove(destination)
                except OSError as err:
                    rollback_errors.append((relative_path, str(err)))
            if rollback_errors:
                raise RuntimeError("Bootstrap update failed and rollback encountered errors (backup preserved at {!r})".format(backup_dir))
            shutil.rmtree(backup_dir, ignore_errors=True)
            raise
        else:
            shutil.rmtree(backup_dir, ignore_errors=True)
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


try:
    from mudae_core import (
        ClaimCoordinator, ClaimOutcome, CommandPacer, GlobalIntervalCoordinator, SecretStore, ServerResetCoordinator, UpdateError, apply_update, discover_update_manifest, get_update_manifest_url, recover_interrupted_update,
        active_stagger_seconds, normal_roll_behavior_flags, lurker_window_state, basic_panic_claim_fallback_is_active, can_resume_claim_interrupted_rolls, can_spend_restore_on_character, snipe_owner_allowed, calculate_kakera_power_cost, classify_claim_owner, classify_claim_text, clear_status_dirty, daily_rolls_decision, ResetAnchor, snap_to_reset_minute, bounded_sanity_deadline, ensure_sanity_deadline_safe, normal_action_status_policy, normal_roll_action_state_is_dirty, defer_normal_roll_window, normal_roll_window_is_deferred, normal_roll_batch_fits_window, normal_roll_start_window, normal_roll_has_usable_window, saved_rolls_that_fit, lurker_panic_lead_minutes, mk_full_power_wait_is_unchanged, NORMAL_ROLL_PREROLL_RESERVE_SECONDS, ROLL_BOUNDARY_ATTRIBUTION_GUARD_SECONDS, is_roll_result_cross_boundary_ambiguous,
        consume_tu_urgent_bypass, consume_current_tu_urgency_for_backoff,
        cooldown_deadline, defer_tu_queries, dynamic_claim_round, same_claim_cycle_deadline, format_update_changelog, has_free_claim_button, initialize_status_tracking,
        is_claim_announcement_for_character,
        is_newer_version, looks_like_tu_status_snapshot,
        mark_status_dirty, pause_interruptible_sleep, prepare_active_presets, record_tu_failure,
        record_tu_success, reconcile_private_claim_deadline, reconcile_roll_reset_deadline, roll_reset_wait_minutes, rolls_usage_is_active, set_client_paused, status_dirty_fields, parse_claim_denied_cooldown,
        status_message_addresses_identity, status_refresh_reasons, tu_cache_seconds_remaining, tu_retry_wait, has_perk_eight_discount,
        find_refreshed_component_button, get_kakera_emoji_targets, get_regular_kakera_filter_reason, has_op_perk_five_marker,
        has_purple_kakera_button, is_character_sphere_emoji, kakera_embed_text, kakera_interaction_key, list_includes_purple,
        KakeraInteractionLedger, KakeraPowerLedger, NormalRollActionOwner, NormalRollCycleState, get_normal_roll_cycle_state, reconcile_authoritative_current_roll_count as reconcile_authoritative_roll_count_state_only, add_roll_cycle_uncertainty, add_provisional_roll_cycle_uncertainty, remove_roll_cycle_uncertainty, mark_roll_cycle_count_uncertain, roll_cycle_needs_authoritative_reconcile, roll_cycle_uncertainty_requires_status, normal_roll_schedule_count, can_clear_roll_status_after_exact_batch, claim_roll_count_reconciliation, release_roll_count_reconciliation, record_definite_normal_roll_consumption, record_ambiguous_normal_roll_consumption, rearm_existing_normal_roll_action, resolve_pending_boundary_roll_uncertainty, resolve_pending_boundary_roll_and_rearm, successor_roll_cycle_id, roll_cycle_matches_anchor_lineage, PendingMkRollOperation, RollActionTiming, RollCommandCorrelation, interaction_command_name, mudae_command_ack_matches, mudae_command_rejection_matches, next_daily_rolls_wake_deadline, normalized_mudae_command_matches, normalize_character_sphere_emoji, parse_kakera_result, queued_kakera_sort_key, roll_replenishment_cycle_key,
        should_refill_kakera_power, sphere_target_matches, unique_messages_by_id,
        resolve_kakera_power_threshold,
        parse_sphere_game_status, SphereButtonBudget, SphereRuntime, WebhookDispatcher,
        SPHERE_GAME_KINDS, any_sphere_game_enabled,
        character_series_line, name_or_series_is_configured_wish, series_line_has_emoji,
        PendingStatusRequest, coalesce_status_request, is_tu_still_required,
    )
    from mudae_core.bot_config import configure_client, apply_live_config
    from mudae_core.preset_reload import LivePresetReload, clean_preset, validate_live_preset
    from mudae_core.config import atomic_write_json, load_json, seconds_until_window_end, validate_preset
    from mudae_core.loot import LootAutomation
    from mudae_core.roll_mode import adaptive_slash_ledger
    from mudae_core.account_state import AccountStateStore, default_state_path
    from mudae_core.totals import parse_sphere_game_result
except (ModuleNotFoundError, ImportError) as core_error:
    missing_module = str(getattr(core_error, "name", ""))
    if missing_module and not missing_module.startswith("mudae_core"):
        raise
    if not missing_module and "mudae_core" not in str(core_error):
        raise
    _bootstrap_modular_core()
    import importlib
    importlib.invalidate_caches()
    for loaded_module in list(sys.modules):
        if loaded_module == "mudae_core" or loaded_module.startswith("mudae_core."):
            sys.modules.pop(loaded_module, None)
    from mudae_core import (
        ClaimCoordinator, ClaimOutcome, CommandPacer, GlobalIntervalCoordinator, SecretStore, ServerResetCoordinator, UpdateError, apply_update, discover_update_manifest, get_update_manifest_url, recover_interrupted_update,
        active_stagger_seconds, normal_roll_behavior_flags, lurker_window_state, basic_panic_claim_fallback_is_active, can_resume_claim_interrupted_rolls, can_spend_restore_on_character, snipe_owner_allowed, calculate_kakera_power_cost, classify_claim_owner, classify_claim_text, clear_status_dirty, daily_rolls_decision, ResetAnchor, snap_to_reset_minute, bounded_sanity_deadline, ensure_sanity_deadline_safe, normal_action_status_policy, normal_roll_action_state_is_dirty, defer_normal_roll_window, normal_roll_window_is_deferred, normal_roll_batch_fits_window, normal_roll_start_window, normal_roll_has_usable_window, saved_rolls_that_fit, lurker_panic_lead_minutes, mk_full_power_wait_is_unchanged, NORMAL_ROLL_PREROLL_RESERVE_SECONDS, ROLL_BOUNDARY_ATTRIBUTION_GUARD_SECONDS, is_roll_result_cross_boundary_ambiguous,
        consume_tu_urgent_bypass, consume_current_tu_urgency_for_backoff,
        cooldown_deadline, defer_tu_queries, dynamic_claim_round, same_claim_cycle_deadline, format_update_changelog, has_free_claim_button, initialize_status_tracking,
        is_claim_announcement_for_character,
        is_newer_version, looks_like_tu_status_snapshot,
        mark_status_dirty, pause_interruptible_sleep, prepare_active_presets, record_tu_failure,
        record_tu_success, reconcile_private_claim_deadline, reconcile_roll_reset_deadline, roll_reset_wait_minutes, rolls_usage_is_active, set_client_paused, status_dirty_fields, parse_claim_denied_cooldown,
        status_message_addresses_identity, status_refresh_reasons, tu_cache_seconds_remaining, tu_retry_wait, has_perk_eight_discount,
        find_refreshed_component_button, get_kakera_emoji_targets, get_regular_kakera_filter_reason, has_op_perk_five_marker,
        has_purple_kakera_button, is_character_sphere_emoji, kakera_embed_text, kakera_interaction_key, list_includes_purple,
        KakeraInteractionLedger, KakeraPowerLedger, NormalRollActionOwner, NormalRollCycleState, get_normal_roll_cycle_state, reconcile_authoritative_current_roll_count as reconcile_authoritative_roll_count_state_only, add_roll_cycle_uncertainty, add_provisional_roll_cycle_uncertainty, remove_roll_cycle_uncertainty, mark_roll_cycle_count_uncertain, roll_cycle_needs_authoritative_reconcile, roll_cycle_uncertainty_requires_status, normal_roll_schedule_count, can_clear_roll_status_after_exact_batch, claim_roll_count_reconciliation, release_roll_count_reconciliation, record_definite_normal_roll_consumption, record_ambiguous_normal_roll_consumption, rearm_existing_normal_roll_action, resolve_pending_boundary_roll_uncertainty, resolve_pending_boundary_roll_and_rearm, successor_roll_cycle_id, roll_cycle_matches_anchor_lineage, PendingMkRollOperation, RollActionTiming, RollCommandCorrelation, interaction_command_name, mudae_command_ack_matches, mudae_command_rejection_matches, next_daily_rolls_wake_deadline, normalized_mudae_command_matches, normalize_character_sphere_emoji, parse_kakera_result, queued_kakera_sort_key, roll_replenishment_cycle_key,
        should_refill_kakera_power, sphere_target_matches, unique_messages_by_id,
        resolve_kakera_power_threshold,
        parse_sphere_game_status, SphereButtonBudget, SphereRuntime, WebhookDispatcher,
        SPHERE_GAME_KINDS, any_sphere_game_enabled,
        character_series_line, name_or_series_is_configured_wish, series_line_has_emoji,
        PendingStatusRequest, coalesce_status_request, is_tu_still_required,
    )
    from mudae_core.bot_config import configure_client, apply_live_config
    from mudae_core.preset_reload import LivePresetReload, clean_preset, validate_live_preset
    from mudae_core.config import atomic_write_json, load_json, seconds_until_window_end, validate_preset
    from mudae_core.roll_mode import adaptive_slash_ledger
    from mudae_core.loot import LootAutomation
    from mudae_core.account_state import AccountStateStore, default_state_path
    from mudae_core.totals import parse_sphere_game_result

if os.name == 'nt':
    import msvcrt
from discord.utils import time_snowflake

# discord.py-self asks a third-party API for the client properties at login.
# When that API is down it scrapes discord.com itself, and that scraper no
# longer matches Discord's pages: login then dies with IndexError. Read the
# build number from the small sentry asset instead and never fail the login
# over it.
DISCORD_FALLBACK_BUILD_NUMBER = 634304
DISCORD_FALLBACK_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)


async def _discord_build_number(session):
    try:
        login_page = await (await session.get("https://discord.com/login", timeout=7)).text()
        for asset in re.findall(r"assets/+(sentry\.[0-9a-f]+\.js)", login_page):
            asset_text = await (await session.get("https://discord.com/assets/" + asset, timeout=7)).text()
            match = re.search(r"buildNumber\D{1,5}(\d{5,7})", asset_text)
            if match:
                return int(match.group(1))
    except Exception:
        pass
    logging.getLogger("discord.utils").warning(
        "Could not fetch client build number. Using %s.", DISCORD_FALLBACK_BUILD_NUMBER
    )
    return DISCORD_FALLBACK_BUILD_NUMBER


def _install_discord_login_fallbacks():
    utils = discord.utils
    original_user_agent = getattr(utils, "_get_user_agent", None)
    if hasattr(utils, "_get_build_number"):
        utils._get_build_number = _discord_build_number
    if original_user_agent is None or getattr(original_user_agent, "_mudaremote_safe", False):
        return

    async def _discord_user_agent(session):
        try:
            user_agent = await original_user_agent(session)
            if isinstance(user_agent, str) and "Chrome/" in user_agent:
                return user_agent
        except Exception:
            pass
        return DISCORD_FALLBACK_USER_AGENT

    _discord_user_agent._mudaremote_safe = True
    utils._get_user_agent = _discord_user_agent


_install_discord_login_fallbacks()

from mudae_core.claiming import restore_rule, restore_skip_reason, rt_not_used_line, valuable_rt_line
from mudae_core.fast_setup import FastSetup
from mudae_core import account_names as _account_names
from mudae_core.perk_upgrade import Perk10Settings, PerkUpgrader, sphere_games_pending
from mudae_core.auto_give import AutoGiveSettings, MainAccountGiver
from mudae_core.harem_give import HaremGiveSettings, HaremGiver, MainPartner, main_confirming, main_receiving
from mudae_core import manual_commands as _manual
from mudae_core.claiming import CLAIM_WINDOW_SECONDS, hybrid_defers_roll, roll_age_seconds, window_closed_line
from mudae_core.account_roles import account_label_for, labelled_message
from mudae_core import alt_roll_claim as _alt_claim
from mudae_core import main_alt_coop as _coop
from mudae_core.coordinator import SideRollCoordinator
from mudae_core.memory_diag import install_interaction_limit, memory_report, release_free_memory
from mudae_core.key_limit import AREA_OTHER, end_key_limit_pause, key_limit_blocks, start_key_limit_pause
from mudae_core.logs import action_summary, build_line as build_log_line, is_secret_like
from mudae_core import best_roll_claim as _best_roll
from mudae_core.totals import KAKERA as TOTAL_KAKERA, SPHERES as TOTAL_SPHERES, SOURCE_MANUAL

from discord.state import ConnectionState as _DiscordConnectionState

install_interaction_limit(_DiscordConnectionState)

try:
    from discord.http import Route
except ImportError:
    Route = None

# Bot Identification
BOT_NAME = "MudaRemote"
from mudae_core.versioning import (
    CURRENT_VERSION,
    load_startup_update_check_setting,
    load_update_channel_setting,
    resolve_update_channel,
    save_startup_update_check_setting,
    save_update_channel_setting,
)

if "--beta" in sys.argv:
    os.environ["MUDAREMOTE_UPDATE_CHANNEL"] = "beta"
elif "--stable" in sys.argv or "--main" in sys.argv:
    os.environ["MUDAREMOTE_UPDATE_CHANNEL"] = "main"
if "--version" in sys.argv:
    try:
        _v_idx = sys.argv.index("--version")
        if _v_idx + 1 < len(sys.argv):
            os.environ["MUDAREMOTE_TARGET_VERSION"] = sys.argv[_v_idx + 1]
    except Exception:
        pass
IS_TERMUX = "TERMUX_VERSION" in os.environ or ("PREFIX" in os.environ and "com.termux" in os.environ["PREFIX"])

# Global Pause State
_global_paused = False
_active_clients = []
# A $tu the player sent by hand stands in for the bot's own for this long.
MANUAL_TU_MAX_AGE_SECONDS = 30.0
# A /tu reply this soon after the bot's own /tu in that channel is the bot's.
OWN_SLASH_TU_REPLY_SECONDS = 30.0
_active_clients_lock = threading.Lock()
_mobile_runtime_stop_event = threading.Event()
_mobile_client_close_futures = {}
# Profiles stopped on their own (per-profile Stop on Android); the other profiles keep running.
_mobile_stopped_presets = set()
# Single accounts stopped from Home (per-account Stop): (profile name, account index; 1 = the main).
_mobile_stopped_accounts = set()
_menu_active = threading.Event()
_original_terminal_settings = None

_claim_coordinator = ClaimCoordinator()
_server_reset_coordinator = ServerResetCoordinator()
_tu_interval_coordinator = GlobalIntervalCoordinator()
# Main and alts of one profile claim each other's good rolls (mudae_core.alt_roll_claim).
# The board decides which account may try; _claim_coordinator still owns the click.
_alt_roll_board = _alt_claim.AltRollBoard()
_profile_accounts = _alt_claim.ProfileAccounts()
# The one "nobody of this profile can claim it" line per wished card, whichever
# account of the profile writes it first.
_profile_card_lines = {}
_profile_card_lines_lock = threading.Lock()
# Main and alts take each other's kakera (mudae_core.main_alt_coop): one decision per button.
_kakera_share_board = _alt_claim.AltRollBoard()
# Side rolls: an alt (an extra token of a preset) rolls for the main (the first token).
_side_roll_coordinator = SideRollCoordinator()
SIDE_HANDOFF_TIMEOUT_SECONDS = 600.0
SIDE_LEFTOVER_DECISION_WAIT_SECONDS = 8.0


def _account_link_key(client):
    link = getattr(client, "_account_link", None)
    return getattr(link, "key", None)


def _first_profile_card_line(message_id) -> bool:
    with _profile_card_lines_lock:
        if message_id in _profile_card_lines:
            return False
        _profile_card_lines[message_id] = True
        while len(_profile_card_lines) > 300:
            del _profile_card_lines[next(iter(_profile_card_lines))]
        return True


class _AccountLink:
    """How the other accounts of a preset see one running account.

    Used by the side-roll coordinator and the alt-claims board. Settings are
    read from the client each time, so a live preset reload applies without a
    restart. The judge, the roll-interest check and the side-roll runner are
    set by ``run_bot`` and always run on this account's own event loop.
    """

    def __init__(self, client, preset_name, preset_data):
        self.client = client
        self.group = str(preset_data.get("_source_preset_name") or preset_name)
        self.name = account_label_for(preset_data) or preset_name
        self.key = "{}#{}".format(self.group, id(client))
        try:
            self.account_index = max(1, int(preset_data.get("_account_index", 1) or 1))
        except (TypeError, ValueError):
            self.account_index = 1
        self.label = _alt_claim.roller_label_for(
            account_label_for(preset_data) or ("main" if self.account_index == 1 else "alt"))
        self.roll_for_main = None
        self.judge_alt_roll = None
        self.roll_interest = None
        self.judge_kakera_share = None

    @property
    def user_id(self):
        user = getattr(self.client, "user", None)
        return getattr(user, "id", None)

    @property
    def channel_id(self):
        try:
            return int(getattr(self.client, "target_channel_id", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def is_ready(self):
        try:
            return bool(self.client.is_ready()) and self.user_id is not None
        except Exception:
            return False

    def is_paused(self):
        return bool(getattr(self.client, "is_paused", False) or getattr(self.client, "key_limit_hit", False))

    def is_rolling(self):
        return bool(getattr(self.client, "is_actively_rolling", False))

    def rolls_left(self):
        try:
            return int(getattr(self.client, "rolls_left", 0) or 0)
        except (TypeError, ValueError):
            return 0

    # The main's side of the hand-off.
    def options(self):
        return {
            "enabled": bool(getattr(self.client, "side_rolls_for_main", False)),
            "max_sides": getattr(self.client, "side_rolls_max_per_reset", 1),
            "leftovers": bool(getattr(self.client, "side_claim_leftovers", False)),
        }

    def claim_open(self):
        client = self.client
        return bool(
            getattr(client, "claim_right_available", False)
            and not getattr(client, "is_paused", False)
        )

    def claim_reset_key(self):
        cycle_id = getattr(self.client, "current_claim_cycle_id", None)
        if cycle_id is not None:
            return ("cycle", cycle_id)
        deadline = getattr(self.client, "next_claim_reset_at_utc", None)
        if deadline is None:
            return ("unknown",)
        return ("deadline", deadline.replace(second=0, microsecond=0))

    # The alt's side of the hand-off: run the rolls on this account's own loop.
    async def run_handoff_rolls(self, handoff):
        if self.roll_for_main is None:
            raise RuntimeError("this account is not ready to roll for the main")
        try:
            side_loop = self.client.loop
        except Exception:
            side_loop = None
        current_loop = asyncio.get_running_loop()
        if side_loop is None or side_loop is current_loop or not side_loop.is_running():
            return await self.roll_for_main(handoff)
        future = asyncio.run_coroutine_threadsafe(self.roll_for_main(handoff), side_loop)
        try:
            return await asyncio.wrap_future(future)
        except asyncio.CancelledError:
            future.cancel()
            raise

    # Alt claims: the main and its alts take each other's good rolls.
    def alt_roll_precheck(self, allow_restore=False):
        """Why this account cannot take another account's roll now (quick look), or None.

        ``allow_restore``: an account without a claim counts when its own $rt
        settings allow $rt on another account's roll ("Use $rt Automatically"
        on, "$rt only on own rolls" off)."""
        kind, reason = self.handoff_claim_kind()
        if kind == _alt_claim.CLAIM or (kind == _alt_claim.RESTORE and allow_restore):
            return None
        if kind == _alt_claim.RESTORE:
            return "has no claim now"
        return reason

    def handoff_claim_kind(self, own_roll=False, rolling_blocks=True):
        """``(kind, reason)`` for a roll of the profile handed to this account (quick look).

        ``kind``: ``_alt_claim.CLAIM`` (a free claim), ``_alt_claim.RESTORE``
        (only its $rt, allowed by its own $rt settings; the value is checked
        when it judges the roll) or None with the reason.
        ``rolling_blocks=False``: a wish or a snipe is claimed mid-batch, as the
        account's own real-time claim does."""
        client = self.client
        if self.judge_alt_roll is None or not self.is_ready():
            return None, "is not connected"
        if getattr(client, "is_paused", False):
            return None, "is paused"
        if key_limit_blocks(client, AREA_OTHER):
            return None, "is paused at the key limit"
        kind, reason = _alt_claim.claim_kind(
            claim_available=bool(getattr(client, "claim_right_available", False)),
            restore_blocker=_alt_claim.handoff_restore_blocker(
                rt_available=getattr(client, "rt_available", False) is True,
                auto_rt_enabled=client_rt_automatic(client),
                rt_only_self_rolls=bool(getattr(client, "rt_only_self_rolls", False)),
                own_roll=own_roll,
                rt_in_flight=bool(getattr(client, "_rt_command_in_flight", None)),
            ),
        )
        if kind is None:
            return None, ("has no claim now" if reason == "has no claim and no $rt now" else reason)
        if getattr(client, "is_claiming", False) or getattr(client, "pending_claim", None) is not None:
            return None, "is busy claiming"
        if (rolling_blocks and getattr(client, "is_actively_rolling", False)
                and _coop.rolling_blocks_taking(getattr(client, "key_mode", False))):
            return None, "is rolling its own batch"
        return kind, None

    def handoff_capacity(self, channel_id=None):
        """"claim", "rt" or None: can this alt take a roll of its main now?

        Read from this account's live state only (never a $tu)."""
        client = self.client
        return _coop.alt_capacity(
            ready=self.is_ready(),
            paused=bool(getattr(client, "is_paused", False)),
            key_limited=key_limit_blocks(client, AREA_OTHER),
            same_channel=channel_id is None or self.channel_id == channel_id,
            can_be_asked=self.judge_alt_roll is not None and bool(getattr(client, _coop.ROLL_ON_SETTING, False)),
            busy_for_main=_side_roll_coordinator.handoff_for_side(self.key) is not None,
            claim_available=getattr(client, "claim_right_available", None),
            rt_available=getattr(client, "rt_available", None),
            # The account's own $rt rule, as every claim reads it ("Use $rt for a valuable roll" counts).
            auto_rt_enabled=client_rt_automatic(client),
            rt_only_self_rolls=bool(getattr(client, "rt_only_self_rolls", False)),
        )

    def kakera_share_precheck(self, channel_id):
        """Why this account is not asked about a sibling's kakera now (quick look), or None."""
        client = self.client
        if self.judge_kakera_share is None or not self.is_ready():
            return "is not connected"
        if not getattr(client, _coop.SHARE_KAKERA_SETTING, False):
            return "has \"take each other's kakera\" off"
        if getattr(client, "is_paused", False):
            return "is paused"
        if key_limit_blocks(client, AREA_OTHER):
            return "is paused at the key limit"
        if self.channel_id != channel_id:
            return "does not roll in this channel"
        return None

    def _own_loop(self):
        try:
            return self.client.loop
        except Exception:
            return None

    def start_alt_roll_judge(self, message_id, channel_id, roller_label, card, trusted_why=None):
        """Schedule the judge on this account's loop; the board carries the answer.

        Used both ways: an alt asks its main, or the main asks one of its alts
        (``trusted_why`` = the roller's verdict on its roll)."""
        judge = self.judge_alt_roll
        if judge is None:
            return False
        return self._run_on_own_loop(judge(message_id, channel_id, roller_label, card, trusted_why))

    def start_kakera_share_judge(self, board_key, message_id, channel_id, position, emoji_name, roller_label):
        judge = self.judge_kakera_share
        if judge is None:
            return False
        return self._run_on_own_loop(judge(board_key, message_id, channel_id, position, emoji_name, roller_label))

    def _run_on_own_loop(self, coroutine):
        """Schedule a coroutine on this account's own loop (False = could not)."""
        own_loop = self._own_loop()
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        if own_loop is None or own_loop is current_loop or not own_loop.is_running():
            if current_loop is None:
                coroutine.close()
                return False
            current_loop.create_task(coroutine)
            return True
        asyncio.run_coroutine_threadsafe(coroutine, own_loop)
        return True

    async def ask_roll_interest(self, message_id, channel_id, timeout=3.0):
        """Smart mode: ``(wanted, why)`` for a roll under THIS account's own rules, or None."""
        interest = self.roll_interest
        if interest is None or not self.is_ready() or self.channel_id != channel_id:
            return None
        own_loop = self._own_loop()
        current_loop = asyncio.get_running_loop()
        try:
            if own_loop is None or own_loop is current_loop or not own_loop.is_running():
                return await asyncio.wait_for(interest(message_id), timeout=timeout)
            future = asyncio.run_coroutine_threadsafe(interest(message_id), own_loop)
            try:
                return await asyncio.wait_for(asyncio.wrap_future(future), timeout=timeout)
            except asyncio.TimeoutError:
                future.cancel()
                return None
        except asyncio.CancelledError:
            raise
        except Exception:
            return None


TU_GLOBAL_INTERVAL_SECONDS = 2.0
# A permanently busy channel must never stall status refreshes (and therefore
# rolling) forever; after this much cumulative quiet-channel waiting, send $tu
# regardless of the last message age.
TU_INACTIVITY_MAX_TOTAL_WAIT_SECONDS = 120.0

def client_restore_rule(client):
    """(automatic, explicit minimum) of this account's $rt: the one $rt decision every path uses.

    "Use $rt for a valuable roll" replaces "Use $rt Automatically" and
    "Minimum Value for $rt" when on (mudae_core.claiming.restore_rule)."""
    return restore_rule(
        auto_rt_enabled=bool(getattr(client, "auto_rt_enabled", False)),
        rt_min_kakera=getattr(client, "rt_min_kakera", 0),
        valuable_on=bool(getattr(client, "rt_valuable_roll_enabled", False)),
        valuable_min=getattr(client, "rt_valuable_roll_min_kakera", 300),
    )


def client_rt_automatic(client):
    """May this account send $rt by itself?"""
    return client_restore_rule(client)[0]


def _cached_own_message(client, message_id):
    """This account's own copy of a message it already received (no request)."""
    connection = getattr(client, "_connection", None)
    getter = getattr(connection, "_get_message", None)
    if callable(getter):
        try:
            found = getter(message_id)
        except Exception:
            found = None
        if found is not None:
            return found
    try:
        cached = list(getattr(client, "cached_messages", None) or ())
    except Exception:
        cached = []
    for message in reversed(cached):
        if getattr(message, "id", None) == message_id:
            return message
    return None


def _client_rolls_in_guild(client, guild_id):
    """Return whether the client's roll channel is in this server.

    Servers keep their own roll reset minute, so a $tu seen in one server must
    not move the reset of an account that only shares membership there.
    """
    get_channel = getattr(client, "get_channel", None)
    channel_id = getattr(client, "target_channel_id", None)
    if guild_id is None or channel_id is None or not callable(get_channel):
        return False
    channel = get_channel(channel_id)
    channel_guild = getattr(channel, "guild", None)
    return getattr(channel_guild, "id", None) == guild_id


def _apply_shared_reset_snapshot(client, snapshot):
    """Apply only server-wide reset boundaries, never another user's private state."""
    observed_at = getattr(snapshot, "observed_at_utc", None)
    roll_deadline = getattr(snapshot, "roll_reset_at_utc", None)

    if observed_at is None:
        return

    previous_observation = getattr(client, "_shared_reset_observed_at_utc", None)
    if previous_observation is not None and observed_at < previous_observation:
        return
    client._shared_reset_observed_at_utc = observed_at

    observed_fields = getattr(snapshot, "observed_fields", frozenset())
    if "rolls" in observed_fields and roll_deadline is not None:
        roll_anchor = getattr(client, "roll_reset_anchor", None)
        advance_fn = getattr(client, "_advance_predicted_reset_cycles", None)
        if roll_anchor is not None and getattr(roll_anchor, "confidence", False):
            if advance_fn is not None:
                advance_fn(observed_at)
            # A peer's rounded timer can already describe the following hour.
            # Preserve our pending boundary so its cycle still advances locally;
            # only a private count can establish an early account rollover.
            roll_deadline, _ = reconcile_roll_reset_deadline(
                roll_anchor.next_boundary_at_utc, observed_at, roll_deadline,
            )
            changed, refined = roll_anchor.observe(roll_deadline, observed_at)
            client.roll_reset_at_utc = roll_anchor.next_boundary_at_utc
        elif roll_anchor is not None:
            changed, refined = roll_anchor.observe(roll_deadline, observed_at)
            client.roll_reset_at_utc = roll_anchor.next_boundary_at_utc
            client.current_roll_cycle_id = roll_anchor.cycle_id_for_boundary(
                roll_anchor.next_boundary_index - 1
            )
            state = get_normal_roll_cycle_state(client, client.current_roll_cycle_id)
            if state is not None and not getattr(state, "remaining_authoritative", False):
                if not getattr(client, "normal_roll_replenishment_capacity_confidence", False):
                    state.proven_fresh = False
                    state.remaining = None
                    state.remaining_authoritative = False
            if advance_fn is not None:
                advance_fn(observed_at)
            sync_fn = getattr(client, "_schedule_private_roll_count_sync", None)
            if sync_fn is not None and client.current_roll_cycle_id is not None:
                state = get_normal_roll_cycle_state(client, client.current_roll_cycle_id)
                needs_sync = bool(
                    getattr(client, "rolling_enabled", True)
                    and (state is None or state.remaining is None or getattr(state, "count_uncertain", False))
                )
                if needs_sync:
                    interval_seconds = float(client.roll_interval) * 60.0
                    current_cycle_started_at = (
                        roll_anchor.next_boundary_at_utc - datetime.timedelta(seconds=interval_seconds)
                    )
                    sync_base = max(observed_at, current_cycle_started_at)
                    sync_fn(
                        client.current_roll_cycle_id,
                        sync_base,
                        reason="shared-reset-private-count",
                    )
        else:
            previous_roll_deadline = getattr(client, "roll_reset_at_utc", None)
            client.roll_reset_at_utc, roll_boundary_advanced = reconcile_roll_reset_deadline(
                previous_roll_deadline,
                observed_at,
                roll_deadline,
            )
            if roll_boundary_advanced:
                client.us_pulled_this_cycle = 0
                client.us_failed_this_cycle = False
                client._us_retry_after = 0.0
            if advance_fn is not None:
                advance_fn(observed_at)

ANSI_COLOR_CODE = re.compile(r"\x1b\[[0-9;]*m")
ENABLE_PROCESSED_OUTPUT = 0x0001
ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004


def _switch_on_console_colors(get_mode, set_mode):
    """Return False only for a console that refuses ANSI colors."""
    mode = get_mode()
    if mode is None or mode & ENABLE_VIRTUAL_TERMINAL_PROCESSING:
        return True
    return bool(set_mode(mode | ENABLE_PROCESSED_OUTPUT | ENABLE_VIRTUAL_TERMINAL_PROCESSING))


def console_supports_colors(stream=None):
    if os.name != "nt":
        return True
    try:
        import ctypes
        import ctypes.wintypes
        import msvcrt

        handle = ctypes.wintypes.HANDLE(msvcrt.get_osfhandle((stream or sys.stdout).fileno()))
        kernel32 = ctypes.windll.kernel32
        mode = ctypes.wintypes.DWORD()

        def get_mode():
            # Files and pipes have no console mode.
            return mode.value if kernel32.GetConsoleMode(handle, ctypes.byref(mode)) else None

        def set_mode(value):
            return kernel32.SetConsoleMode(handle, ctypes.wintypes.DWORD(value))

        return _switch_on_console_colors(get_mode, set_mode)
    except Exception:
        return True


def console_text(text):
    return text if console_supports_colors() else ANSI_COLOR_CODE.sub("", text)


class BotLogger:
    _file_lock = threading.Lock()
    # One file per preset for each run, kept whole: logs/<preset>-<start time>_log.txt
    _log_dir_name = "logs"
    _session_log_paths = {}
    # The preset's own tokens: removed from every line next to the token pattern.
    _known_secrets = set()
    COLORS = {
        "INFO": "\033[94m", "CLAIM": "\033[92m", "KAKERA": "\033[93m",
        "ERROR": "\033[91m", "CHECK": "\033[95m", "RESET": "\033[36m",
        "WARN": "\033[33m", "ENDC": "\033[0m"
    }
    DEBUG_CATEGORY_PATTERNS = {
        "claim": ("claim", "wishlist", "wish", "divorce", "$rt", "forcedivorce"),
        "kakera": ("kakera", "$mk", "$dk", "power", "react"),
        "roll": ("roll", "$us", "key mode", "panic"),
        "status": ("$tu", "status", "reset", "cooldown", "available"),
        "sphere": ("sphere", "$oh", "$oc", "harvest", "chest"),
        "coordination": ("coordinator", "stagger", "preset", "account"),
    }

    @classmethod
    def _debug_category(cls, message):
        lowered = str(message or "").casefold()
        for category, markers in cls.DEBUG_CATEGORY_PATTERNS.items():
            if any(marker in lowered for marker in markers):
                return category
        return "other"

    @staticmethod
    def _log_file_stem(preset_name):
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(preset_name or ""))
        return stem.strip().rstrip(". ")[:80] or "MudaRemote"

    @classmethod
    def _log_path_for(cls, preset_name):
        """Caller holds _file_lock. The start time is fixed by the preset's first line."""
        key = str(preset_name or "MudaRemote")
        path = cls._session_log_paths.get(key)
        if path is None:
            directory = os.path.join(get_base_path(), cls._log_dir_name)
            os.makedirs(directory, exist_ok=True)
            started = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            path = os.path.join(directory, f"{cls._log_file_stem(key)}-{started}_log.txt")
            cls._session_log_paths[key] = path
        return path

    @classmethod
    def register_secrets(cls, *values):
        with cls._file_lock:
            cls._known_secrets.update(str(value) for value in values if value and is_secret_like(value))

    @classmethod
    def reset_secrets(cls):
        """Forget every registered value (runtime reset, tests): none leaks into the next run."""
        with cls._file_lock:
            cls._known_secrets.clear()

    @classmethod
    def log(cls, message, preset_name="MudaRemote", log_type="INFO", client=None):
        original_log_type = str(log_type or "INFO").upper()
        if original_log_type == "DEBUG" and not getattr(client, 'debug_mode', False):
            return
        if original_log_type == "DEBUG":
            allowed_categories = set(getattr(client, "debug_log_categories", ()) or ())
            category = cls._debug_category(message)
            if allowed_categories and "all" not in allowed_categories and category not in allowed_categories:
                return
        log_type_upper = original_log_type
        msg_clean = re.sub(r"^\[[^\]]+\]\s*", "", message)
        if log_type_upper == "DEBUG":
            log_type_upper = "INFO"

        # One line shape for the console, the preset's log file and the
        # webhook: tokens and long ids removed, the feature worked out from
        # the wording (mudae_core.logs).
        with cls._file_lock:
            secrets = tuple(cls._known_secrets)
        formatted = build_log_line(datetime.datetime.now(), preset_name, original_log_type, msg_clean, secrets)

        color_code = cls.COLORS.get(log_type_upper, cls.COLORS["INFO"])
        console_line = console_text(f"{color_code}{formatted}{cls.COLORS['ENDC']}")
        try:
            print(console_line)
        except UnicodeEncodeError:
            encoding = getattr(sys.stdout, "encoding", None) or "ascii"
            print(console_line.encode(encoding, errors="replace").decode(encoding, errors="replace"))
        try:
            with cls._file_lock:
                logs_path = cls._log_path_for(preset_name)
                with open(logs_path, "a", encoding='utf-8') as f:
                    f.write(formatted + "\n")
        except Exception:
            pass
        webhook_types = set(getattr(client, "webhook_log_types", ()) or ())
        if (
            getattr(client, "webhook_url", "")
            and (not webhook_types or "ALL" in webhook_types or original_log_type in webhook_types)
        ):
            WebhookDispatcher.enqueue(client.webhook_url, formatted)

# Mudae groups thousands with commas or dots, and for some users with a normal,
# no-break or narrow no-break space (7 210). Spaces only join full 3-digit groups.
MUDAE_NUMBER = r"\d[\d,.]*(?:[ \u00a0\u202f\u2009]\d{3}(?![\d,.]))*"

REGEX_PATTERNS = {
    "KEYS": r'(?:🔑|<:(?:chaos)?key:\d+>)\s*\(\*?\*?(' + MUDAE_NUMBER + r')\*?\*?\)',
    "OWNER": r'(?:[Bb]elongs to|[Pp]ertence a|[Pp]ertenece a|[Aa]ppartient [àa])\s+(.+?)$',
    "CLAIMS_RANK": r"Claims:\s*#\s*(" + MUDAE_NUMBER + ")",
    "LIKES_RANK": r"Likes:\s*#\s*(" + MUDAE_NUMBER + ")",
    "DK_STOCK": r"\**(\d+)\**\s*\$dk\s*(?:available|dispon[ií]ve(?:l|is)|no estoque|disponible|en stock|disponibles?)",
    "DK_READY": r"\$dk.*?(?:ready|available|pronto|disponible|prêt|dispon[ií]vel|listo)",
    "DK_COOLDOWN": r"(?:next \$dk|próximo \$dk|siguiente \$dk|prochain \$dk).*?\*{0,2}(\d+h)?\s*(\d+)\*{0,2}\s*min",
    "DK_POWER": r"(?:power|poder):\s*\*{0,2}(\d+)%\*{0,2}",
    "DK_CONSUMPTION": r"(?:each kakera (?:reaction|button) consumes|cada (?:reação|botão|botón) de kakera consume|chaque bouton kakera consomme)\s*(\d+)%",
    "P_COOLDOWN": r"(?:next \$p|próximo \$p|prochain \$p).*?\*{0,2}(\d+h)?\s*(\d+)\*{0,2}\s*min",
    "RT_RESET": r"(?:\$rt|recarga|enfriamiento|cool).*?(?:\:|in|em|en|dans|left|restante|restam|falta|tiempo|temps|tempo|restantes|restant)\s*:?\s*\*{0,2}(\d+h)?\s*(\d+)\*{0,2}\s*min",
    "CLAIM_READY": r"(?:(?:you\s+)?_{0,2}(?:can|pode|puedes|pouvez)_{0,2}\s+(?:claim|se casar|reclamar|vous (?:re)?marier)|(?:claim|marry|casamento|reclamo|mariage).*?(?:is\s+)?(?:ready|available|pronto|dispon[ií]vel|disponible|prêt))",
    "CLAIM_RESET": r"(?:next claim|próximo|siguiente|prochain|tempo|temps|falta)\s+(?:reset|reclamo|tempo|temps|um tempo).*?(?:in|em|en|dans|left|restante|restant|falta|dentro de)\s*:?\s*\*{0,2}(\d+h)?\s*(\d+)\*{0,2}\s*min",
    "CLAIM_COOLDOWN": r"(?:can't|não pode|no puedes|avant de|falta\s+um\s+tempo).*?(?:claim|casar|reclamar|remarier).*?\*{0,2}(\d+h)?\s*(\d+)\*{0,2}\s*min",
    "CLAIM_INTERVAL_COOLDOWN": r"(?:next interval begins in|intervalo comienza en|intervalo começa em|intervalle commence dans)\s*\*{0,2}(\d+h)?\s*(\d+)\*{0,2}\s*min",
    "GENERIC_COOLDOWN": r"\*{0,2}(\d+h)?\s*(\d+)\*{0,2}\s*min",
    "ROLL_RESET": r"(?:reset in|reinicialização é em|siguiente reinicio.*?en|prochain rolls reset dans)\s+\*{0,2}(\d+h)?\*{0,2}\s*\*{0,2}(\d+)\*{0,2}\s*min",
    "KAKERA_COOLDOWN": r"(?:react|pegar|reagir|reaccionar|réagir).*?\*{0,2}(\d+h)?\s*(\d+)\*{0,2}\s*min",
    "MK_BONUS": r"\(\+\*{0,2}([\d,.]+)\*{0,2}\s+\$mk\)",
    "ROLLS_COUNT": r"(?:you have|vous avez|tienes|você tem)\s+\*{0,2}([\d,.]+)\*{0,2}\s+rolls?(.*?)(?:left|restantes?|restants?\b)",
    "ROLL_LIMIT": r"\broulette is limited to\s+\*{0,2}[\d,.]+\*{0,2}\s+uses? per hour\b",
    "KEY_LIMIT": r"\b(?:limit of|limite de|límite de)\s+\*{0,2}\d[\d,.]*\*{0,2}\s+(?:keys|chaves|llaves)\b",
    "BONUS_ROLLS": r"\(\+\*{0,2}([\d,.]+)\*{0,2}\s+\$(us|mk)\)",
    "ROLL_RESET_TU": r"(?:reset|reinicialização|reinicio).*?(?:in|em|en|dans)\s+(?:.*?)\*{0,2}(\d+h)?\*{0,2}\s*\*{0,2}(\d+)\*{0,2}\s*min",
    "KAKERA_EARNED": r"\+(\d+)\s*<:kakera:",
    "BOLD_TEXT": r"\*\*(.+?)\*\*",
    "KAKERA_VALUE": r"\**(" + MUDAE_NUMBER + r")\**<:kakera:",
    "MAINTENANCE": r"For\s+(?:some|(\d+))\s+minutes",
    "EXTRA_ROLLS": r"\+\**(\d+)\**\s*rolls?",
    "CHAOS_POWER_DISCOUNT": r"\b50\s*%\s*(?:kakera power discount when you clicked on this chaos kakera|discount on the react power used for this chaos kakera)\b",
    "USER_BOLD": r"^\s*\*\*([^*]+)\*\*"
}

def parse_hm(m):
    if not m: return 0, 0
    h_s, m_s = m.groups(default="")
    return (int(re.sub(r"\D", "", h_s)) if h_s else 0), (int(re.sub(r"\D", "", m_s)) if m_s else 0)

def parse_timer_minutes(pattern_name, text):
    m = re.search(REGEX_PATTERNS[pattern_name], text, re.IGNORECASE)
    if not m: return None
    h, m_val = parse_hm(m)
    return h * 60 + m_val

# Mudae says we cannot react to kakera but the wait was not parseable (a different phrasing or seconds
# only). Without an expiry the block used to last until a later $tu happened to say "you can react", so a
# single unparsed message silenced every Kakera click until the bot was restarted. Bound it instead.
KAKERA_COOLDOWN_FALLBACK_MINUTES = 5

# A $dk sent right after a paid Kakera click can be refused by Mudae, which marks the $dk message with a
# stop-sign reaction. Pause briefly before sending, watch for that reaction, and retry a refused $dk a
# couple of times; if it is still refused, stop trying for a while instead of waiting for the next $tu.
DK_SETTLE_SECONDS = 0.6
DK_REJECT_WINDOW_SECONDS = 1.2
DK_RETRY_DELAYS = (0.7, 1.5)
DK_REFUSED_PAUSE_SECONDS = 30.0
FREE_EVENT_BONUS_WINDOW_SECONDS = 15.0

def kakera_cooldown_deadline(now_utc, minutes):
    """When a "can't react to kakera" block ends: the reported wait, or a short bounded guess."""
    wait = KAKERA_COOLDOWN_FALLBACK_MINUTES if minutes is None else minutes
    return now_utc + datetime.timedelta(minutes=wait)

def first_configured(mapping, *keys):
    """Return the first explicitly configured value, preserving valid zeroes."""
    for key in keys:
        if key in mapping:
            return mapping[key]
    return None

def print_log(message, preset_name, log_type="INFO"):
    BotLogger.log(message, preset_name, log_type)

def print_system_log(message, log_type="INFO"):
    BotLogger.log(message, BOT_NAME, log_type)

def _debug_log_global(client_ref, log_func, preset, message):
    BotLogger.log(message, preset, "DEBUG", client_ref)

def get_base_path():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


_account_state_store = None
_account_state_store_lock = threading.Lock()


def _get_account_state_store():
    global _account_state_store
    with _account_state_store_lock:
        if _account_state_store is None:
            _account_state_store = AccountStateStore(default_state_path(get_base_path()))
        return _account_state_store


MUDAE_EMOJI_ASSET_DIR = os.path.join(get_base_path(), "mudae_emoji_assets")
_mudae_emoji_asset_tasks = set()
_mudae_emoji_asset_disabled = False


async def cache_mudae_emoji_asset(emoji):
    """Store a real Mudae custom emoji locally for the preset editor."""
    name = str(getattr(emoji, "name", "") or "")
    emoji_id = getattr(emoji, "id", None)
    if not emoji_id or not re.fullmatch(r"(?:kakera|sp)[A-Za-z0-9]*", name):
        return

    destination = os.path.join(MUDAE_EMOJI_ASSET_DIR, f"{name}.png")
    if os.path.isfile(destination):
        return

    global _mudae_emoji_asset_disabled
    try:
        os.makedirs(MUDAE_EMOJI_ASSET_DIR, exist_ok=True)
    except OSError:
        # A read-only install, like the cloud worker, cannot keep the artwork.
        # Stop trying instead of failing once for every roll with buttons.
        _mudae_emoji_asset_disabled = True
        return
    url = f"https://cdn.discordapp.com/emojis/{emoji_id}.png?size=64&quality=lossless"

    def download():
        response = requests.get(url, timeout=(3.05, 10))
        response.raise_for_status()
        temporary = f"{destination}.tmp"
        with open(temporary, "wb") as handle:
            handle.write(response.content)
        os.replace(temporary, destination)

    try:
        await asyncio.to_thread(download)
    except Exception:
        # The picker retains its built-in colour fallback if Discord's CDN is
        # unavailable or a custom emoji has been removed.
        return


def schedule_mudae_emoji_asset_cache(client, message):
    """Cache real button artwork without delaying roll/claim handling."""
    if _mudae_emoji_asset_disabled:
        return
    for component in getattr(message, "components", ()) or ():
        for button in getattr(component, "children", ()) or ():
            emoji = getattr(button, "emoji", None)
            name = str(getattr(emoji, "name", "") or "")
            if not re.fullmatch(r"(?:kakera|sp)[A-Za-z0-9]*", name):
                continue
            task_key = (getattr(emoji, "id", None), name)
            if not task_key[0] or task_key in _mudae_emoji_asset_tasks:
                continue
            _mudae_emoji_asset_tasks.add(task_key)
            task = client.loop.create_task(cache_mudae_emoji_asset(emoji))
            task.add_done_callback(lambda _task, key=task_key: _mudae_emoji_asset_tasks.discard(key))

def _request_status_check_all():
    with _active_clients_lock:
        clients = list(_active_clients)
    for c in clients:
        request = getattr(c, "_request_forced_status_check", None)
        loop = getattr(c, "loop", None)
        if request is None or loop is None or not loop.is_running():
            continue
        loop.call_soon_threadsafe(request)
    print_system_log("Checking $tu on every bot now.", "INFO")


def _toggle_global_pause():
    global _global_paused
    _global_paused = not _global_paused
    with _active_clients_lock:
        for c in _active_clients:
            set_client_paused(c, _global_paused)
    print_system_log("⏸️  Bot paused. Press 'p' again to resume." if _global_paused else "▶️  Bot resumed. Operations continuing.", "WARN" if _global_paused else "INFO")


def is_ambiguous_component_interaction_error(error):
    """Return whether an interaction was sent but Discord omitted its ACK event."""
    invalid_data = getattr(discord, "InvalidData", ())
    return isinstance(error, invalid_data) and "Did not receive a response from Discord" in str(error)


def _request_mobile_client_close(client):
    """Schedule at most one close coroutine for a mobile Discord client."""
    client_key = id(client)
    with _active_clients_lock:
        existing = _mobile_client_close_futures.get(client_key)
        if existing is not None and not existing.done():
            return existing
        loop = getattr(client, "loop", None)
        if not loop or not loop.is_running():
            return None
        client._mobile_owned_loop = loop
        close_coro = client.close()
        try:
            future = asyncio.run_coroutine_threadsafe(close_coro, loop)
        except Exception:
            close_coro.close()
            return None
        _mobile_client_close_futures[client_key] = future
        return future


def _close_client_on_mobile_stop(client):
    """Own the Stop hand-off until the client loop appears or the run exits."""
    while True:
        with _active_clients_lock:
            if client not in _active_clients:
                return
        if not _mobile_runtime_stop_event.wait(0.05):
            continue
        try:
            if client.is_closed():
                return
        except Exception:
            pass
        future = _request_mobile_client_close(client)
        if future is None:
            continue
        try:
            future.result(timeout=8.0)
        except Exception:
            pass
        return

def _keyboard_listener_thread():
    if os.name == 'nt':
        while True:
            try:
                if _menu_active.is_set():
                    time.sleep(0.2)
                    continue
                if not msvcrt.kbhit():
                    time.sleep(0.05)
                    continue
                ch = msvcrt.getch()
                if ch in (b'\xe0', b'\x00'):
                    if msvcrt.kbhit(): msvcrt.getch()
                    continue
                if ch in (b'p', b'P'):
                    _toggle_global_pause()
                elif ch in (b't', b'T'):
                    _request_status_check_all()
            except Exception:
                time.sleep(5)
    else:
        if IS_TERMUX:
            return
        import tty, termios, select
        global _original_terminal_settings
        try:
            fd = sys.stdin.fileno()
            old_settings = termios.tcgetattr(fd)
            _original_terminal_settings = old_settings
            try:
                tty.setcbreak(fd)
                while True:
                    if _menu_active.is_set():
                        while _menu_active.is_set():
                            time.sleep(0.1)
                        try:
                            termios.tcflush(fd, termios.TCIFLUSH)
                            tty.setcbreak(fd)
                        except Exception: pass
                        continue
                    if select.select([sys.stdin], [], [], 0.1)[0]:
                        if _menu_active.is_set(): continue
                        ch = sys.stdin.read(1)
                        if ch == '\x1b':
                            while select.select([sys.stdin], [], [], 0.01)[0]: sys.stdin.read(1)
                            continue
                        if ch.lower() == 'p': _toggle_global_pause()
                        elif ch.lower() == 't': _request_status_check_all()
            finally:
                termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        except Exception:
            while True: time.sleep(5)

def _start_keyboard_listener():
    t = threading.Thread(target=_keyboard_listener_thread, daemon=True)
    t.start()

try:
    _start_keyboard_listener()
except Exception:
    pass

UPDATE_URL = get_update_manifest_url()

def _confirm_update_in_console(latest_version, changelog):
    print(f"\nMudaRemote v{latest_version} is available.\n")
    print("Changelog:")
    print(changelog)
    print()
    if not getattr(sys.stdin, "isatty", lambda: False)():
        print_system_log("Update confirmation is unavailable in this session. Update skipped.", "WARN")
        return False
    try:
        answer = input("Install this update now? [y/N/off]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    if answer == "off":
        save_startup_update_check_setting(False)
        print_system_log(
            "Update check at startup is off. Turn on Check for Updates at Startup in the editor, "
            "or set check_updates_on_start to true in settings.json, to get it back.",
            "INFO",
        )
        return False
    return answer in {"y", "yes"}



def cleanup_after_update():
    """Run interrupted-update recovery and sweep stale frozen-update leftovers.

    The frozen PowerShell helper cleans up after itself on every exit path it
    survives; this only repairs artifacts from a helper that was killed
    mid-transaction. Safe to call at every startup.
    """
    base_path = get_base_path()
    try:
        recover_interrupted_update(base_path)
    except Exception as e:
        print_system_log(f"Interrupted update recovery skipped: {e}", "WARN")
    try:
        from mudae_core.updater import cleanup_update_artifacts
        for action in cleanup_update_artifacts(base_path, sys.executable if getattr(sys, 'frozen', False) else None):
            print_system_log(f"Update cleanup: {action}", "INFO")
    except Exception as e:
        print_system_log(f"Update artifact cleanup skipped: {e}", "WARN")


def _emit_update_progress(progress, phase, message):
    """Forward one best-effort toolkit-independent update phase to the caller."""
    if progress is None:
        return
    try:
        progress(phase, message)
    except Exception:
        pass


def check_for_updates(confirm_update=None, channel=None, target_version=None, progress=None):
    if not UPDATE_URL:
        return "disabled"
    is_frozen = getattr(sys, 'frozen', False)
    is_android = os.environ.get("TERMUX_VERSION") == "MudaRemote-Android" or bool(os.environ.get("MUDAREMOTE_RUNTIME_HOME"))
    base_path = get_base_path()
    target_ver = target_version or os.environ.get("MUDAREMOTE_TARGET_VERSION")

    try:
        if target_ver:
            print_system_log(f"Target version requested: {target_ver}. Fetching release manifest...", "RESET")
            _emit_update_progress(progress, "manifest", "Fetching release manifest for {}...".format(target_ver))
            from mudae_core.versioning import fetch_manifest_for_version
            data = fetch_manifest_for_version(requests, target_ver, channel=channel)
            latest_version = data.get("version") or str(target_ver)
        else:
            resolved_channel = resolve_update_channel(channel, CURRENT_VERSION, base_path)
            channel_label = "Beta" if resolved_channel == "beta" else "Stable"
            print_system_log(f"Checking for updates... (Channel: {channel_label}, Current: v{CURRENT_VERSION}, Mode: {'Android' if is_android else ('EXE' if is_frozen else 'Script')})", "RESET")
            _emit_update_progress(progress, "manifest", "Checking {} channel for updates...".format(channel_label))
            discovery = discover_update_manifest(
                requests,
                current_version=CURRENT_VERSION,
                channel=resolved_channel,
                frozen=is_frozen,
                timeout=(3.05, 8.0),
            )
            if discovery.get("status") == "error":
                print_system_log(discovery.get("error", "Update check failed."), "WARN")
                _emit_update_progress(progress, "error", discovery.get("error", "Update check failed."))
                return "failed"
            if discovery.get("status") != "available":
                print_system_log("You are up to date.", "INFO")
                return "current"
            data = discovery["manifest"]
            latest_version = discovery["version"]
        changelog = format_update_changelog(data)
        confirmation = confirm_update or (
            (lambda v, c: True) if is_android else _confirm_update_in_console
        )
        if not confirmation(latest_version, changelog):
            print_system_log(f"Update to v{latest_version} was skipped. Your current files and presets were not changed.", "INFO")
            return "skipped"

        if is_android:
            if str(target_ver or "").strip().lower().startswith("android-"):
                raise UpdateError("APK releases cannot be installed into the Android Python runtime. Install the APK from its release page.")
            runtime_home = os.environ.get("MUDAREMOTE_RUNTIME_HOME") or os.environ.get("HOME") or base_path
            try:
                import android_bridge
                result_raw = android_bridge.check_and_apply_update(runtime_home, force=True, manifest_override=data)
                result_json = json.loads(result_raw)
                if result_json.get("status") in {"updated", "staged"}:
                    print_system_log(f"Verified Python source update v{latest_version} applied to Android storage. Will be used on next start.", "INFO")
                    return "source"
                if result_json.get("status") == "error":
                    raise UpdateError(result_json.get("error", "Android update failed"))
                return "current"
            except ImportError:
                raise UpdateError("Android updates must be applied through the Android runtime bridge.")
        _emit_update_progress(progress, "applying", "Installing update...")
        result = apply_update(
            requests,
            data,
            CURRENT_VERSION,
            base_path,
            frozen=is_frozen,
            executable=sys.executable,
            force=bool(target_ver),
            progress=progress,
        )
        if result == "frozen":
            print_system_log("Verified update staged. The updater helper replaces MudaRemote and relaunches it once this process exits.", "RESET")
            return "frozen"
        if result == "git":
            print_system_log("This installation is managed by Git. No files were changed; run 'git pull' to update.", "INFO")
            return "git"
        if result == "current":
            print_system_log("You are up to date.", "INFO")
            return "current"
        print_system_log("Verified full source update applied to disk.", "RESET")
        return "source"
    except Exception as e:
        print_system_log(f"Update failed: {e}", "ERROR")
        _emit_update_progress(progress, "error", str(e))
        return "failed"
presets = {}
presets_path = os.path.join(get_base_path(), "presets.json")


def load_desktop_presets():
    """Initialize legacy CLI state only when the desktop entry point runs."""
    global presets
    if not os.path.exists(presets_path):
        try:
            atomic_write_json(presets_path, {})
            print_system_log(f"Created missing {presets_path}", "INFO")
        except Exception as e:
            print_system_log(f"Error creating {presets_path}: {e}", "ERROR")
    try:
        loaded = load_json(presets_path, {})
        store = SecretStore(get_base_path())
        for name, data in loaded.items():
            data["tokens"] = store.get_tokens(name, data.get("tokens") or data.get("token", ""))
            data["token"] = data["tokens"][0] if data["tokens"] else ""
        # Android injects into this mapping before launching account threads.
        presets.clear()
        presets.update(loaded)
    except Exception as e:
        print_system_log(f"Failed to load {presets_path}: {e}", "ERROR")
        sys.exit(1)

TARGET_BOT_ID = 432610292342587392
CLAIM_EMOJIS = ['💖', '💗', '💘', '❤️', '💓', '💕', '♥️']
KAKERA_EMOJIS = ['kakeraY', 'kakeraO', 'kakeraR', 'kakeraW', 'kakeraL', 'kakeraP', 'kakeraD', 'kakeraC', 'kakera']
CHAOS_KAKERA_EMOJIS = ['kakeraY', 'kakeraO', 'kakeraR', 'kakeraW', 'kakeraL', 'kakeraP', 'kakeraD', 'kakeraC', 'kakera']
# Smart Timing ends its batch this long before the claim reset, so the last
# characters are still claimable when the claim comes back.
SMART_TIMING_FINISH_LEAD_SECONDS = 5.0
# A sphere seen while the sphere button quota looks used up is clicked at most
# once per this window, in case Mudae shows spheres past the cap after all.
SPHERE_STALE_CAP_PROBE_SECONDS = 600.0
# Spheres outside the daily buttons-clicked quota.
SPHERE_QUOTA_FREE_EMOJIS = frozenset({"spm"})
SPHERE_EMOJIS = ['spP', 'spB', 'spT', 'spG', 'spY', 'spO', 'spR', 'sp', 'spW', 'spL', 'spD', 'spM', 'spP2', 'spB2', 'spT2', 'spG2', 'spY2', 'spO2', 'spR2', 'spW2', 'spL2', 'spD2', 'spU']

async def detect_roll_origin(client, message) -> tuple:
    """Return owner plus the exact roll command that produced a character."""
    # 1. If it was rolled via a Slash Command (Interaction)
    interaction = getattr(message, "interaction_metadata", None) or getattr(message, "interaction", None)
    user = getattr(interaction, "user", None)
    if user is not None:
        cmd_name = interaction_command_name(interaction)
        origin_entry = None
        tracker = getattr(client, "roll_command_correlation", None)
        if tracker is not None and user.id == getattr(client.user, "id", None):
            origin_entry = tracker.latest_slash_origin(
                channel_id=message.channel.id,
                created_at_utc=getattr(message, "created_at", None),
                owner_id=user.id,
                command_name=cmd_name,
            )
            if origin_entry is not None:
                tracker.consume_slash_origin(origin_entry, getattr(message, "id", None))
        return (
            user.id,
            str(user.name).casefold(),
            cmd_name,
            None,
            "slash",
            origin_entry,
        )

    # 2. Text responses do not carry interaction metadata. Prefer the bounded
    # command ledger populated directly by sends and gateway-observed commands.
    tracker = getattr(client, "roll_command_correlation", None)
    if tracker is not None:
        origin = tracker.latest_text_origin(
            channel_id=message.channel.id,
            message_id=getattr(message, "id", None),
            created_at_utc=getattr(message, "created_at", None),
            max_age_seconds=15.0,
        )
        if origin is not None:
            tracker.consume_text_origin(origin, getattr(message, "id", None))
            return (
                origin.owner_id,
                origin.owner_name,
                origin.command_name,
                origin.message_id,
                "text",
                origin,
            )

    # 3. History is only a best-effort fallback for generic/manual ownership.
    commands = {"w", "h", "m", "wx", "mx", "hx", "wa", "ha", "ma", "mg", "hg", "wg", "mk", str(getattr(client, "roll_command", "") or "").strip().lower()}
    commands.discard("")
    pattern = re.compile(r"^\s*" + re.escape(client.mudae_prefix) + r"(" + "|".join(map(re.escape, sorted(commands, key=len, reverse=True))) + r")\s*$", re.IGNORECASE)

    try:
        async for msg in message.channel.history(limit=12, before=message):
            if message.created_at and msg.created_at and (message.created_at - msg.created_at).total_seconds() > 10:
                break
            match = pattern.fullmatch((msg.content or "").strip())
            if match:
                return msg.author.id, msg.author.name.casefold(), match.group(1).casefold(), msg.id, "text", None
    except Exception:
        pass

    # 4. Last fallback: Check embed footer for Mudae ownership text if present
    owner_username = None
    if message.embeds:
        embed = message.embeds[0]
        if embed.footer and embed.footer.text:
            m = re.search(REGEX_PATTERNS["OWNER"], embed.footer.text)
            if m:
                owner_username = m.group(1).strip().casefold()

    return None, owner_username, None, None, None, None


async def detect_roll_owner(client, message) -> tuple:
    """Backward-compatible owner-only view of ``detect_roll_origin``."""
    owner_id, owner_name, *_ = await detect_roll_origin(client, message)
    return owner_id, owner_name

def check_is_green(b):
    s = getattr(b, 'style', None)
    return s is not None and (getattr(s, 'value', None) == 3 or str(s).endswith('success') or str(s) == '3')

def is_character_embed(embed):
    return bool(embed and embed.author and embed.author.name and embed.image and embed.image.url and not (embed.thumbnail and embed.thumbnail.url))

def is_free_event(embed):
    if not embed or not embed.description: return False
    desc = embed.description.lower().replace("’", "'")
    return any(k in desc for k in ["it's free!", "é de graça!", "¡es gratis!", "art contest", "new year's contest"])

def has_claim_option(message, embed, claim_emojis):
    if not message.components: return not get_character_owner(embed)
    return any(not getattr(btn, "disabled", False) and getattr(getattr(btn, "emoji", None), "name", None) in claim_emojis for comp in message.components for btn in comp.children)

def unlisted_claim_button_emoji(message, embed, claim_emojis):
    """Return the heart of an unclaimed roll whose claim button is not in Claim Emojis."""
    if not message.components or get_character_owner(embed) or has_claim_option(message, embed, claim_emojis):
        return None
    for comp in message.components:
        for btn in comp.children:
            name = str(getattr(getattr(btn, "emoji", None), "name", None) or "")
            if name and not getattr(btn, "disabled", False) and not name.lower().startswith(("kakera", "sp")):
                return name
    return None

def count_chaos_keys(embed):
    if not embed or not embed.description: return 0
    matches = re.findall(REGEX_PATTERNS["KEYS"], embed.description, re.IGNORECASE)
    return sum(1 for m in matches if int(re.sub(r"[^\d]", "", m)) >= 10)

def get_character_owner(embed):
    if not embed or not embed.footer or not embed.footer.text: return None
    m = re.search(REGEX_PATTERNS["OWNER"], embed.footer.text)
    return m.group(1).strip().lower() if m else None

# A failed claim from a roll batch falls back to the next best rolls of that batch.
CLAIM_FALLBACK_MAX_CANDIDATES = 3
CLAIM_FALLBACK_WINDOW_SECONDS = 120.0

# Mudae writes the wish line in the server's language ("Souhaité par" in French,
# "Deseado por" in Spanish).
WISH_LINE_MARKERS = ("wished by", "souhaité par", "deseado por")

def is_wished_by_self(message, client_user_id: int) -> bool:
    if not (message and message.content): return False
    content = unicodedata.normalize("NFC", message.content).lower()
    return any(k in content for k in WISH_LINE_MARKERS) and client_user_id in [m.id for m in message.mentions]

def parsed_kakera_value(value) -> int:
    """The kakera value read from a roll ("285", 285 or None) as an int (0 when unknown)."""
    try:
        return int(re.sub(r"[^\d]", "", str(value))) if value is not None else 0
    except ValueError:
        return 0


def profile_wish_user_ids(message, user_ids) -> set:
    """The ids among ``user_ids`` that the roll's "Wished by" line names (any language)."""
    if not (message and getattr(message, "content", None)):
        return set()
    content = unicodedata.normalize("NFC", message.content).lower()
    if not any(marker in content for marker in WISH_LINE_MARKERS):
        return set()
    mentioned = {getattr(member, "id", None) for member in (getattr(message, "mentions", None) or ())}
    return {user_id for user_id in (user_ids or ()) if user_id in mentioned}


def parse_mudae_ranks(embed_description: str) -> Tuple[int, int]:
    if not embed_description: return 0, 0
    def get_rank(pattern_name):
        m = re.search(REGEX_PATTERNS[pattern_name], embed_description, re.IGNORECASE)
        return int(re.sub(r"\D", "", m.group(1))) if m else 0
    return get_rank("CLAIMS_RANK"), get_rank("LIKES_RANK")

def apply_runtime_preset(preset_name, preset_data):
    """Queue settings on existing accounts' event loops without reconnecting."""
    errors = validate_live_preset(preset_data)
    if errors:
        return {"status": "invalid", "account_count": 0, "restart_required": [], "errors": errors}
    data = clean_preset(preset_data)
    with _active_clients_lock:
        clients = list(_active_clients)
    queued = 0
    restart = set()
    for client in clients:
        reload = getattr(client, "_preset_reload", None)
        loop = getattr(client, "_mobile_owned_loop", None)
        if reload is None or reload.name != preset_name or loop is None or loop.is_closed():
            continue
        try:
            loop.call_soon_threadsafe(reload.offer, data)
        except RuntimeError:
            continue
        restart.update(reload.restart_required(data))
        queued += 1
    return {"status": "queued" if queued else "inactive", "account_count": queued,
            "restart_required": sorted(restart)}


def run_bot(preset_name, preset_data, log_function=print_log):
    # Shadow the module logger only in this invocation's closures. Desktop still
    # uses BotLogger's console/file/webhook behavior; concurrent accounts cannot
    # change one another's logging policy.
    BotLogger = globals()["BotLogger"]
    BotLogger.register_secrets(preset_data.get("token"), *(preset_data.get("tokens") or ()))
    if preset_data.get("_runtime_mode"):
        secret = str(preset_data.get("token") or "")
        other_secrets = [str(value) for value in (preset_data.get("tokens") or ()) if value]
        secrets = sorted(set([secret] + other_secrets) - {""}, key=len, reverse=True)

        class RuntimeLogger:
            @staticmethod
            def log(message, name=preset_name, log_type="INFO", client_ref=None):
                if str(log_type).upper() == "DEBUG" and not getattr(client_ref or client, "debug_mode", False):
                    return
                safe = str(message)
                safe_name = str(name)
                for value in secrets:
                    safe = safe.replace(value, "[REDACTED]")
                    safe_name = safe_name.replace(value, "[REDACTED]")
                log_function(safe, safe_name, log_type)

        BotLogger = RuntimeLogger

    # A profile with several tokens: every line says which account it is ("main", "alt 1"), never the token.
    account_log_label = account_label_for(preset_data)
    if account_log_label:
        unlabelled_logger = BotLogger

        class LabelledLogger:
            @staticmethod
            def log(message, *args, **kwargs):
                return unlabelled_logger.log(labelled_message(account_log_label, message), *args, **kwargs)

            def __getattr__(self, name):
                return getattr(unlabelled_logger, name)

        BotLogger = LabelledLogger()

    token = preset_data.get("token")
    prefix = preset_data.get("prefix", "/////////////")
    target_channel_id = preset_data.get("channel_id")
    roll_command = preset_data.get("roll_command", "wa")
    delay_seconds = preset_data.get("delay_seconds", 0)
    start_delay = preset_data.get("start_delay", 0)

    client = commands.Bot(command_prefix=prefix, chunk_guilds_at_startup=False, self_bot=True)
    client.is_paused = _global_paused
    client.hourly_tu_refresh = bool(preset_data.get("hourly_tu_refresh", False))
    client._pause_generation = 1 if _global_paused else 0
    client.command_pacer = CommandPacer(0.6, 0.8)
    with _active_clients_lock:
        if _mobile_runtime_stop_event.is_set():
            return
        _active_clients.append(client)
    created_callback = preset_data.get("_runtime_client_created_callback")
    if callable(created_callback):
        created_callback(client)

    # All account workers share this logger. Configure it atomically and keep
    # Client.run from adding another handler for every concurrent account.
    with _active_clients_lock:
        discord_logger = logging.getLogger('discord')
        discord_logger.propagate = False
        handlers = [h for h in discord_logger.handlers if isinstance(h, logging.StreamHandler)]
        for h in handlers:
            discord_logger.removeHandler(h)
        discord.utils.setup_logging(root=False)

    configure_client(
        client, preset_name, preset_data,
        bot_name=BOT_NAME,
        claim_emojis=CLAIM_EMOJIS,
        kakera_emojis=KAKERA_EMOJIS,
        sphere_emojis=SPHERE_EMOJIS,
        slash_available=(Route is not None),
    )
    client._live_preset_ready = False
    client._scheduled_roll_task = None
    client._account_link = _AccountLink(client, preset_name, preset_data)
    # The verified outcome of this account's last claim click per roll (bounded).
    client._claim_outcomes = {}
    _side_roll_coordinator.register(client._account_link)
    _profile_accounts.register(client._account_link)
    client.perk_upgrader = None
    client._perk10_task = None
    client._perk10_last_skip = None
    client._perk10_sphere_status_seen = False
    client.kakera_giver = None
    client.sphere_giver = None
    client.harem_giver = None
    client._gift_partner = None
    client._auto_give_task = None
    client._auto_give_last_skip = {}
    client._harem_give_task = None
    client._harem_give_last_skip = None
    client._runtime_mode = bool(preset_data.get("_runtime_mode", False))
    client._runtime_instance_id = preset_data.get("_runtime_instance_id")

    def apply_saved_settings(data):
        previous_perk10_now_round = client.perk10_now_round
        changed = apply_live_config(
            client, data, bot_name=BOT_NAME, claim_emojis=CLAIM_EMOJIS,
            kakera_emojis=KAKERA_EMOJIS, sphere_emojis=SPHERE_EMOJIS,
            slash_available=(Route is not None),
        )
        # The lifecycle wrapper reuses this dictionary after a client failure.
        # Keep successfully applied behavior across that recovery as well.
        for key in clean_preset(preset_data):
            preset_data.pop(key, None)
        preset_data.update(data)
        if changed:
            update_dynamic_thresholds()
            if "scheduled_roll_times" in changed:
                task = client._scheduled_roll_task
                if task is not None:
                    task.cancel()
                client._scheduled_roll_task = None
                client.scheduled_roll_due = False
                if client.rolling_enabled and client.scheduled_roll_times:
                    client._scheduled_roll_task = client.loop.create_task(scheduled_roll_task(client._main_channel))
            if changed.intersection(("fast_setup", "fast_setup_round", "fast_setup_message")):
                client.loop.create_task(run_live_fast_setup())
            if changed.intersection(("auto_perk10", "perk10_min_spheres", "perk10_max_characters",
                                     "perk10_daily_cap", "perk10_amount")):
                schedule_perk10("settings changed")
            if "perk10_now_round" in changed and client.perk10_now_round > previous_perk10_now_round:
                client.loop.create_task(run_perk10_now())
            if "pause_on_key_limit" in changed and not client.pause_on_key_limit:
                finish_key_limit_pause("Pause on Key Limit was turned off")
            if changed.intersection(("main_account_id", "auto_perk10", "auto_give_kakera", "give_kakera_threshold",
                                     "give_kakera_amount_mode", "give_kakera_daily_cap", "auto_give_spheres",
                                     "sphere_give_interval_min", "spheres_keep")):
                schedule_auto_give("settings changed")
            if changed.intersection(("main_account_id", "auto_give_harem", "harem_give_trigger", "harem_give_pages",
                                     "harem_give_characters", "harem_give_value", "harem_check_hours",
                                     "harem_give_daily_cap")):
                schedule_harem_give("settings changed")
            wake_status_loop()
        return changed

    client._preset_reload = LivePresetReload(
        client, preset_data, apply_saved_settings,
        lambda message, level: BotLogger.log(message, preset_name, level),
        path=None if preset_data.get("_live_preset_push_only") else presets_path,
        name=preset_data.get("_source_preset_name", preset_name),
        observer=preset_data.get("_preset_outcome_observer"),
    )

    # Window estimates retain configured slash speed: a shared claim window can
    # reset mid-batch. Dispatch and actual pacing follow the current mode.
    def effective_slash_rolls():
        return adaptive_slash_ledger.should_use_slash(client)

    account_index = int(client.persistent_stagger_seconds // active_stagger_seconds(1))

    BotLogger.log(
        f"Automated Staggering: Assigned active index {account_index} (Preset: '{preset_name}') -> "
        f"+{client.persistent_stagger_seconds}s startup offset applied.",
        preset_name, "INFO"
    )

    def is_inactive_hour() -> bool:
        if not client.inactive_hours: return False
        now = datetime.datetime.now()
        return any(
            seconds_until_window_end(start_value, end_value, now) is not None
            for start_value, end_value in client.inactive_hours
        )

    def seconds_until_active() -> float:
        if not client.inactive_hours: return 0
        now = datetime.datetime.now()
        waits = [
            seconds_until_window_end(start_value, end_value, now)
            for start_value, end_value in client.inactive_hours
        ]
        waits = [wait for wait in waits if wait is not None]
        return min(waits) if waits else 0

    def wake_status_loop():
        event = getattr(client, '_immediate_check_event', None)
        if event is not None:
            event.set()

    def request_status_refresh(fields=None, reason="state-change", urgent=False):
        _is_new, is_coalesced = coalesce_status_request(
            client, fields=fields, reason=reason, urgent=urgent,
        )
        if is_coalesced:
            BotLogger.log(
                f"Coalesced $tu refresh: {reason} into pending status check ({', '.join(sorted(fields or []))}).",
                preset_name,
                "DEBUG",
                client,
            )
        wake_status_loop()

    def finish_key_limit_pause(why, generation=None):
        """End this account's key-limit pause (the hour is over, or the switch was turned off)."""
        if not end_key_limit_pause(client, generation):
            return
        BotLogger.log(f"Key-limit pause is over ({why}); rolling again.", preset_name, "INFO")
        request_status_refresh({"claim", "rolls"}, reason="key-limit-recovery", urgent=True)

    def invalidate_rt_after_failed_attempt(message_id=None, reason="rt-attempt-inconclusive"):
        """Stop reusing a stale RT snapshot after Mudae gives no usable result."""
        client.rt_available = False
        client.rt_available_at_utc = None
        if message_id is not None:
            failed_ids = getattr(client, "_rt_failed_message_ids", set())
            failed_ids.add(message_id)
            if len(failed_ids) > 1000:
                failed_ids.clear()
        request_status_refresh({"claim", "rt"}, reason=reason, urgent=True)

    def schedule_external_kakera_power_reconcile():
        """Release losing external-click reservations without starting a global $tu wave."""
        handle = getattr(client, "_kakera_power_reconcile_handle", None)
        if handle is not None and not handle.cancelled():
            return

        def reconcile():
            client._kakera_power_reconcile_handle = None
            pending_count = client.kakera_power_ledger.pending_count
            if pending_count <= 0:
                return
            client.kakera_power_ledger.clear()
            mark_dk_power_changed()
            BotLogger.log(
                f"No account-specific Kakera result for {pending_count} click(s); "
                "released reserved power without $tu.",
                preset_name,
                "DEBUG",
                client,
            )

        client._kakera_power_reconcile_handle = client.loop.call_later(8.0, reconcile)

    def cancel_external_kakera_power_reconcile():
        """Cancel the reservation timeout after Mudae confirms every pending click."""
        handle = getattr(client, "_kakera_power_reconcile_handle", None)
        if handle is None or handle.cancelled():
            return False
        handle.cancel()
        client._kakera_power_reconcile_handle = None
        return True

    def schedule_points_refresh(deadline):
        if deadline is None:
            return
        delay = max(
            5.0,
            (deadline - datetime.datetime.now(datetime.timezone.utc)).total_seconds() + 2.0,
        )
        client.loop.call_later(
            delay,
            request_status_refresh,
            {"points"},
            "p-reset",
        )

    def schedule_dk_schedule_refresh(schedule, local_now):
        # Without this wake the schedule is only checked on the next ordinary
        # $tu, which can be an hour or more after the configured minute.
        due = next_dk_schedule_at(schedule, local_now)
        if due is None:
            return
        existing = getattr(client, "_dk_schedule_wake_handle", None)
        if existing is not None and not existing.cancelled():
            if getattr(client, "_dk_schedule_wake_at", None) == due:
                return
            existing.cancel()
        client._dk_schedule_wake_at = due
        client._dk_schedule_wake_handle = client.loop.call_later(
            max(5.0, (due - local_now).total_seconds() + 2.0),
            request_status_refresh,
            {"dk"},
            "dk-schedule",
            True,
        )

    def restore_rule_now():
        # (automatic, explicit minimum); "Use $rt for a valuable roll" replaces the older pair when on.
        return client_restore_rule(client)

    def restore_min_kakera():
        # $rt has its own threshold; 0 keeps Minimum Value to Claim.
        return restore_rule_now()[1] or client.min_kakera

    def valuable_rt_wants(kakera_value):
        # With the claim used, a roll worth the valuable-roll minimum is wanted even below Minimum Value to Claim.
        return (
            getattr(client, "rt_valuable_roll_enabled", False)
            and client.rt_available
            and not client.claim_right_available
            and int(kakera_value or 0) >= restore_rule_now()[1]
        )

    def log_rt_not_used(message_id, card, kakera_value, reason):
        """Say once per roll why $rt was not spent on a card the claim rules want."""
        seen = getattr(client, "_rt_not_used_logged", None)
        if seen is None:
            seen = client._rt_not_used_logged = set()
        if not reason or message_id in seen:
            return
        if len(seen) > 1000:
            seen.clear()
        seen.add(message_id)
        BotLogger.log(rt_not_used_line(card, kakera_value, reason), preset_name, "CLAIM", client)

    def scheduled_dk_wake_due():
        # A due Auto $dk time needs its own $tu even while a counted roll
        # action waits for its reset; only the wake's "dk" demand counts, so a
        # refused $dk is not retried in a loop.
        if not (client.auto_dk_enabled and client.rolling_enabled and client.dk_stock_count > 0):
            return False
        if "dk" not in status_dirty_fields(client):
            return False
        schedule = parse_dk_schedule_time(getattr(client, "dk_schedule_time", ""))
        if schedule is None:
            return False
        return scheduled_dk_window_if_due(
            schedule,
            datetime.datetime.now().astimezone(),
            getattr(client, "_last_scheduled_dk_window", None),
        ) is not None

    def set_claim_cooldown(minutes, source="Mudae", wake=False):
        cooldown_minutes = max(0, int(minutes or 0))
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        proposed_deadline = snap_to_reset_minute(
            cooldown_deadline(now_utc, cooldown_minutes),
            getattr(client, "server_reset_minute", None),
            now_utc,
        )
        previous_deadline = getattr(client, "next_claim_reset_at_utc", None)
        deadline, changed = reconcile_private_claim_deadline(
            previous_deadline,
            now_utc,
            proposed_deadline,
        )
        client.claim_right_available = False
        client.next_claim_reset_at_utc = deadline
        client.claim_cooldown_until_utc = deadline
        if changed:
            BotLogger.log(
                f"Claim deadline updated: source={source} old={previous_deadline} new={deadline}",
                preset_name,
                "DEBUG",
                client,
            )
        client._claim_reset_refresh_requested = False
        if wake:
            wake_status_loop()
        return deadline

    def claim_identities(guild=None):
        user = getattr(client, 'user', None)
        if user is None:
            return []
        identities = [getattr(user, 'name', ''), getattr(user, 'display_name', '')]
        user_id = getattr(user, 'id', None)
        member = guild.get_member(user_id) if guild is not None and user_id is not None else None
        member_display_name = getattr(member, 'display_name', '')
        if member_display_name:
            identities.append(member_display_name)
        return identities

    def message_addresses_self(message):
        """Match the addressed account exactly instead of by unsafe substring."""
        user = getattr(client, 'user', None)
        if user is None:
            return False
        user_id = getattr(user, 'id', None)
        guild = getattr(message, 'guild', None)
        identities = claim_identities(guild)
        return status_message_addresses_identity(
            getattr(message, 'content', ''),
            identities,
            user_id=user_id,
        )

    def is_farm_character_name(name):
        normalized = str(name or "").strip().casefold()
        return any(normalized == item.casefold() for item in client.farm_characters)

    def is_wish_or_starwish(message, embed):
        name = getattr(getattr(embed, "author", None), "name", "")
        series = character_series_line(getattr(embed, "description", ""))
        return (
            name_or_series_is_configured_wish(
                name,
                series,
                client.wishlist,
                client.series_wishlist,
            )
            or is_wished_by_self(message, getattr(getattr(client, "user", None), "id", 0))
            or series_line_has_emoji(getattr(embed, "description", ""))
        )

    def is_tu_response_for_self(message):
        if getattr(getattr(message, 'author', None), 'id', None) != TARGET_BOT_ID:
            return False
        text = str(getattr(message, 'content', '') or '')
        if re.search(REGEX_PATTERNS["ROLL_LIMIT"], text, re.IGNORECASE):
            return False
        match = re.match(REGEX_PATTERNS["USER_BOLD"], text)
        if not match:
            return False
        identities = [identity.casefold() for identity in claim_identities(getattr(message, 'guild', None)) if identity]
        if match.group(1).strip().casefold() not in identities:
            return False
        lowered = text.lower()
        status_markers = ("roll", "$rt", "$dk", "$daily", "$p", "$us", "claim", "react")
        return any(marker in lowered for marker in status_markers)

    def capture_tu_response(message):
        future = getattr(client, '_tu_response_future', None)
        if future is None or future.done():
            return False
        expected_channel_id = getattr(client, '_tu_response_channel_id', None)
        if expected_channel_id is not None and getattr(message.channel, 'id', None) != expected_channel_id:
            return False
        if not is_tu_response_for_self(message):
            return False
        future.set_result(message.content)
        return True

    def is_bot_command_channel(channel_id):
        """True for the channels this bot rolls, snipes or sends commands in."""
        if channel_id is None:
            return False
        command_channel = getattr(client, "command_channel", None)
        return (
            channel_id in {client.target_channel_id, *client.snipe_channels, getattr(command_channel, "id", None)}
            or str(channel_id) == str(client.command_channel_id_preset)
        )

    def capture_manual_tu_response(message):
        """Keep the reply to a $tu the player sent, so the bot can use it instead of its own."""
        future = getattr(client, '_tu_response_future', None)
        if future is not None and not future.done():
            return False
        channel_id = getattr(getattr(message, 'channel', None), 'id', None)
        command = client.manual_watch.current()
        typed_tu = command is not None and command.kind == _manual.TU and command.channel_id == channel_id
        interaction = getattr(message, 'interaction_metadata', None) or getattr(message, 'interaction', None)
        interaction_user = getattr(getattr(interaction, 'user', None), 'id', None)
        interaction_name = str(getattr(interaction, 'name', '') or '').strip().lower().lstrip('/')
        slash_tu = interaction_name == "tu" and interaction_user is not None and interaction_user == getattr(client.user, 'id', None)
        if not (typed_tu or slash_tu):
            return False
        # Mudae's status is per server: a $tu used anywhere else says nothing
        # about the server this bot plays in.
        if not is_bot_command_channel(channel_id):
            return False
        # The bot sends /tu itself too, and Mudae's reply to it carries our own
        # user id. Reading that as the player's started a new status pass after
        # every $tu, which spammed $tu and rolls.
        own_slash = getattr(client, '_own_slash_tu_sent', None)
        if (
            slash_tu and not typed_tu and own_slash is not None and own_slash[0] == channel_id
            and time.monotonic() - own_slash[1] <= OWN_SLASH_TU_REPLY_SECONDS
        ):
            return False
        if not is_tu_status_snapshot_for_self(message):
            return False
        client._manual_tu_snapshot = (message.content, time.monotonic())
        BotLogger.log("Reading the $tu you sent by hand.", preset_name, "INFO", client)
        request_status_refresh({"claim", "rolls"}, "manual-tu", True)
        return True

    def take_manual_tu_snapshot(consume=False):
        saved = getattr(client, '_manual_tu_snapshot', None)
        if saved is None:
            return None
        content, seen_at = saved
        if time.monotonic() - seen_at > MANUAL_TU_MAX_AGE_SECONDS:
            client._manual_tu_snapshot = None
            return None
        if consume:
            client._manual_tu_snapshot = None
        return content

    def request_forced_status_check():
        client._forced_tu_requested = True
        BotLogger.log("Checking $tu now (requested from the keyboard).", preset_name, "INFO", client)
        request_status_refresh({"claim", "rolls"}, "keyboard-tu", True)

    client._request_forced_status_check = request_forced_status_check

    def observe_shared_tu_resets(message):
        """Share only the server-wide roll reset boundary from visible ``$tu``."""
        if getattr(getattr(message, 'author', None), 'id', None) != TARGET_BOT_ID:
            return False
        guild = getattr(message, 'guild', None)
        if guild is None or not looks_like_tu_status_snapshot(getattr(message, 'content', '')):
            return False

        content = str(message.content or '')
        lowered = content.lower()
        observed_at = datetime.datetime.now(datetime.timezone.utc)

        roll_minutes = None
        rolls_match = re.search(REGEX_PATTERNS["ROLLS_COUNT"], lowered, re.DOTALL)
        if rolls_match:
            roll_minutes = parse_timer_minutes("ROLL_RESET_TU", lowered[rolls_match.end():])
        if roll_minutes is None:
            roll_minutes = parse_timer_minutes("ROLL_RESET", lowered)

        roll_deadline = (
            cooldown_deadline(observed_at, roll_minutes)
            if roll_minutes is not None
            else None
        )
        snapshot, changed = _server_reset_coordinator.observe(
            getattr(guild, 'id', None),
            getattr(message, 'id', None),
            observed_at,
            roll_reset_at_utc=roll_deadline,
        )
        if not changed or snapshot is None:
            return False

        with _active_clients_lock:
            active_clients = list(_active_clients)
        for active_client in active_clients:
            try:
                if not _client_rolls_in_guild(active_client, guild.id):
                    continue
                active_loop = getattr(active_client, 'loop', None)
                if active_loop is not None and active_loop.is_running():
                    active_loop.call_soon_threadsafe(
                        _apply_shared_reset_snapshot,
                        active_client,
                        snapshot,
                    )
            except Exception:
                continue
        return True

    def is_tu_status_snapshot_for_self(message):
        if not is_tu_response_for_self(message):
            return False
        interaction = (
            getattr(message, 'interaction_metadata', None)
            or getattr(message, 'interaction', None)
        )
        command_name = str(getattr(interaction, 'name', '') or '').strip().lower().lstrip('/')
        return command_name == "tu" or looks_like_tu_status_snapshot(message.content)

    def claim_text_message_matches_attempt(message, pending):
        """Scope both gateway and history evidence to this new claim attempt."""
        if (
            getattr(getattr(message, "author", None), "id", None) != TARGET_BOT_ID
            or not getattr(message, "content", None)
            or getattr(getattr(message, "channel", None), "id", None)
            != getattr(pending.get("channel"), "id", None)
        ):
            return False
        message_id = getattr(message, "id", None)
        if message_id is None or message_id <= pending["confirmation_min_id"]:
            return False
        reference_id = getattr(getattr(message, "reference", None), "message_id", None)
        return reference_id is None or reference_id == pending.get("message_id")

    def record_claim_text_evidence(message):
        pending = getattr(client, 'pending_claim', None)
        if not pending or not claim_text_message_matches_attempt(message, pending):
            return
        evidence = classify_claim_text(
            message.content,
            pending['character_name'],
            claim_identities(getattr(message, "guild", None)),
            user_id=getattr(getattr(client, 'user', None), 'id', None),
        )
        if evidence.outcome == ClaimOutcome.INCONCLUSIVE:
            return
        client._claim_text_evidence = evidence
        event = getattr(client, '_claim_evidence_event', None)
        if event is not None:
            event.set()

    def process_claim_cooldown_message(message):
        if not getattr(message, 'content', None) or getattr(message, 'embeds', None):
            return False
        # A manual /tu (or another MudaRemote instance's /tu) is already an
        # authoritative status snapshot, not a rejected claim. Refreshing in
        # response makes two running instances trigger each other forever.
        if is_tu_status_snapshot_for_self(message):
            return False
        c_low = message.content.lower()
        if not message_addresses_self(message):
            return False
        cooldown_minutes = parse_claim_denied_cooldown(c_low)
        match = None
        if cooldown_minutes is None:
            match = re.search(REGEX_PATTERNS["CLAIM_COOLDOWN"], c_low, re.IGNORECASE)
            if not match:
                match = re.search(REGEX_PATTERNS["CLAIM_INTERVAL_COOLDOWN"], c_low, re.IGNORECASE)
        if cooldown_minutes is None and not match:
            return False
        if cooldown_minutes is None:
            hours, minutes = parse_hm(match)
            cooldown_minutes = hours * 60 + minutes
        BotLogger.log(f"Detected claim cooldown message from Mudae: {cooldown_minutes}m left. Locking claim.", preset_name, "WARN")
        set_claim_cooldown(cooldown_minutes, source="Mudae message", wake=False)
        pending = getattr(client, 'pending_claim', None)
        if pending and pending.get("consumes_claim"):
            # This is explicit rejection evidence, not proof that the click
            # consumed a claim. Keep the roll pending until $tu confirms
            # whether it can be retried with a claim right or $rt.
            pending["rejected_by_cooldown"] = True
            request_status_refresh({"claim", "rt"}, reason="claim-rejected-cooldown", urgent=True)
            event = getattr(client, '_claim_evidence_event', None)
            if event is not None:
                event.set()
        else:
            # The rejection itself authoritatively locks a manual claim. There
            # is no pending automated click to resolve, so another $tu would
            # only repeat the same cooldown and can fan out across many alts.
            clear_status_dirty(client, {"claim"})
            wake_status_loop()
        return True

    def process_roll_limit_message(message):
        if not re.search(REGEX_PATTERNS["ROLL_LIMIT"], message.content or "", re.IGNORECASE):
            return False
        interaction = getattr(message, "interaction_metadata", None) or getattr(message, "interaction", None)
        user = getattr(interaction, "user", None)
        is_self = user.id == client.user.id if user is not None else message_addresses_self(message)
        if not is_self:
            return False
        client.interrupt_rolling = True
        client._roll_interrupt_reason = "roll-limit"
        reconcile_authoritative_current_roll_count(0, observation_kind="roll-limit")
        client.predicted_roll_state_valid = False
        client.normal_roll_replenishment_capacity_confidence = False
        request_status_refresh({"rolls"}, reason="roll-limit-reached", urgent=True)
        BotLogger.log("Mudae roll limit reached for this account; stopping rolls and refreshing status.", preset_name, "WARN")
        return True

    def process_kakera_reaction_cooldown_message(message):
        """Record Mudae's immediate $ku rejection before another click is sent."""
        if not getattr(message, 'content', None) or getattr(message, 'embeds', None):
            return False
        if not message_addresses_self(message):
            return False
        c_low = message.content.lower().replace("*", "").replace("_", "")
        if not any(phrase in c_low for phrase in ("can't react to kakera", "não pode reagir", "no puedes reaccionar")):
            return False
        if re.search(REGEX_PATTERNS["ROLLS_COUNT"], c_low, re.DOTALL) or re.search(REGEX_PATTERNS["DK_POWER"], c_low):
            # A $tu reports the same wait as a status line. The status parser
            # owns it; treating it as a refused click zeroed the power estimate
            # and changed the power revision under the $tu that carried it.
            return False

        cooldown_minutes = parse_timer_minutes("KAKERA_COOLDOWN", c_low)
        client.kakera_react_available = False
        client.kakera_react_cooldown_until_utc = kakera_cooldown_deadline(
            datetime.datetime.now(datetime.timezone.utc), cooldown_minutes,
        )
        remaining = f" ({cooldown_minutes}m left)" if cooldown_minutes is not None else ""
        # Mudae refuses a reaction because the real power is below the cost, so
        # the local estimate was too high. Trust the refusal: with an estimate
        # of 0 the next click goes through the $dk refill (or stops cleanly
        # instead of re-clicking Chaos/perk buttons that bypass the block).
        client.current_dk_power = 0
        client.last_dk_power_update_utc = datetime.datetime.now(datetime.timezone.utc)
        client.kakera_power_ledger.clear()
        client._kakera_rejection_revision = getattr(client, "_kakera_rejection_revision", 0) + 1
        mark_dk_power_changed()
        BotLogger.log(
            f"Detected Kakera reaction cooldown from Mudae{remaining}. Blocking further Kakera clicks.",
            preset_name,
            "WARN",
        )
        return True

    async def paced_mudae_action(action, *, is_allowed=None):
        return await client.command_pacer.run(
            action,
            lambda seconds: pause_interruptible_sleep(client, seconds, abort_on_pause=True),
            lambda: not client.is_paused and not is_maintenance_active() and (is_allowed is None or is_allowed()),
        )

    async def guarded_send(channel, content, *, is_allowed=None):
        async def send_now():
            # The gateway can echo the message before send() returns its id.
            token = client.app_sends.expect(getattr(channel, "id", None), content)
            sent = None
            try:
                sent = await channel.send(content)
                return sent
            finally:
                if sent:
                    client.app_sends.confirm(token, getattr(sent, "id", None))
                else:
                    client.app_sends.cancel(token)

        return await paced_mudae_action(send_now, is_allowed=is_allowed)

    async def send_mudae_reaction_command(channel, content, timeout=6.0, on_sent=None, automation_command_name=None):
        """Send a command whose successful execution is acknowledged with ✅."""
        correlation_token = None
        if automation_command_name:
            correlation_token = client.roll_command_correlation.prearm(
                channel_id=channel.id, owner_id=client.user.id,
                owner_name=getattr(client.user, "name", ""),
                command_name=automation_command_name, mode="text",
                automation_owned=True,
            )
        try:
            sent = await guarded_send(channel, content)
        except Exception:
            if correlation_token is not None:
                client.roll_command_correlation.cancel(correlation_token)
            raise
        message_id = getattr(sent, 'id', None)
        if not sent or message_id is None:
            if correlation_token is not None:
                client.roll_command_correlation.cancel(correlation_token)
            return False
        if correlation_token is not None:
            client.roll_command_correlation.finalize(correlation_token, {
                "mode": "text", "message_id": message_id,
                "sent_at_utc": getattr(sent, "created_at", None) or datetime.datetime.now(timezone.utc),
            })
        if on_sent is not None:
            on_sent(sent)
        return await await_mudae_command_ack(message_id, content, timeout)

    async def await_mudae_command_ack(message_id, content, timeout=6.0):
        """Wait for Mudae's ✅ on a command message that was already sent."""
        loop = asyncio.get_running_loop()
        waiter = loop.create_future()
        client._mudae_command_ack_waiters[message_id] = waiter
        if message_id in client._recent_mudae_command_acks and not waiter.done():
            waiter.set_result(True)
        try:
            await asyncio.wait_for(asyncio.shield(waiter), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            BotLogger.log(
                f"No Mudae ✅ acknowledgement for {content}; leaving cached state unchanged.",
                preset_name,
                "WARN",
            )
            return False
        finally:
            client._mudae_command_ack_waiters.pop(message_id, None)
            client._recent_mudae_command_acks.pop(message_id, None)
            if not waiter.done():
                waiter.cancel()

    def rt_command_in_flight(source=None):
        operation = getattr(client, '_rt_command_in_flight', None)
        return bool(operation and (source is None or operation.get('source') == source))

    def clear_rt_command_in_flight(message_id=None):
        operation = getattr(client, '_rt_command_in_flight', None)
        if operation is None or (message_id is not None and operation.get('message_id') != message_id):
            return False
        client._rt_command_in_flight = None
        handle = getattr(client, '_manual_rt_timeout_handle', None)
        if handle is not None and not handle.cancelled():
            handle.cancel()
        client._manual_rt_timeout_handle = None
        return True

    def expire_manual_rt_command(message_id):
        operation = getattr(client, '_rt_command_in_flight', None)
        if not operation or operation.get('source') != 'manual' or operation.get('message_id') != message_id:
            return
        clear_rt_command_in_flight(message_id)
        client._manual_rt_pending_claims.clear()
        BotLogger.log(
            "Manual $rt was not acknowledged; reconciling claim and restore status.",
            preset_name,
            "WARN",
        )
        request_status_refresh({"claim", "rt"}, reason="manual-rt-ack-timeout", urgent=True)

    def begin_rt_command_in_flight(message, source):
        message_id = getattr(message, 'id', None)
        if message_id is None:
            return False
        clear_rt_command_in_flight()
        client._rt_command_in_flight = {
            'message_id': message_id,
            'source': source,
            'created_monotonic': time.monotonic(),
        }
        if source == 'manual':
            client._manual_rt_timeout_handle = client.loop.call_later(
                8.0,
                expire_manual_rt_command,
                message_id,
            )
            BotLogger.log("Manual $rt detected; waiting for Mudae acknowledgement.", preset_name, "INFO")
            if message_id in client._recent_mudae_command_acks:
                apply_rt_acknowledgement(source='manual')
        return True

    def observe_manual_rt_command(message):
        """Track only this account's exact, self-authored configured restore command."""
        if getattr(getattr(message, 'author', None), 'id', None) != getattr(getattr(client, 'user', None), 'id', None):
            return False
        if not normalized_mudae_command_matches(getattr(message, 'content', None), client.mudae_prefix, 'rt'):
            return False
        # The same Discord account may run in another profile on another server;
        # its $rt there restores nothing here.
        rt_channel_id = getattr(getattr(message, 'channel', None), 'id', None)
        if rt_channel_id is not None and not is_bot_command_channel(rt_channel_id):
            return False
        operation = getattr(client, '_rt_command_in_flight', None)
        if operation and operation.get('message_id') == getattr(message, 'id', None):
            return False
        return begin_rt_command_in_flight(message, 'manual')

    def defer_claim_until_manual_rt_ack(msg, is_snipe, kakera_value):
        """Keep one live character claim actionable while a manual restore settles."""
        if not rt_command_in_flight('manual'):
            return False
        message_id = getattr(msg, 'id', None)
        if message_id is None:
            return False
        pending = client._manual_rt_pending_claims
        if not any(item.get('message_id') == message_id for item in pending):
            pending.append({
                'message_id': message_id,
                'channel': getattr(msg, 'channel', None),
                'is_snipe': bool(is_snipe),
                'kakera_value': int(kakera_value or 0),
            })
            if len(pending) > 20:
                del pending[:-20]
        return True

    async def retry_manual_rt_pending_claims():
        pending_claims = list(client._manual_rt_pending_claims)
        client._manual_rt_pending_claims.clear()
        if not client.claim_right_available:
            return
        for pending in sorted(pending_claims, key=lambda item: item.get('kakera_value', 0), reverse=True):
            channel = pending.get('channel')
            message_id = pending.get('message_id')
            if channel is None or message_id is None or _claim_coordinator.is_reserved(message_id):
                continue
            try:
                message = await channel.fetch_message(message_id)
            except Exception:
                continue
            embed = message.embeds[0] if message.embeds else None
            if embed is None or get_character_owner(embed) is not None or not has_claim_option(message, embed, client.claim_emojis):
                continue
            BotLogger.log("Manual $rt acknowledged; retrying the still-actionable character claim.", preset_name, "CLAIM")
            if await claim_character(client, channel, message, is_snipe=pending.get('is_snipe', False), kakera_value=pending.get('kakera_value', 0), allow_rt=False):
                return

    def apply_rt_acknowledgement(source=None):
        """A ✅ on $rt proves it was consumed and a temporary claim was restored."""
        client.rt_available = False
        client.rt_available_at_utc = None
        client.claim_right_available = True
        client.claim_cooldown_until_utc = None
        clear_status_dirty(client, {"claim", "rt"})
        clear_rt_command_in_flight()
        wake_status_loop()
        if source == 'manual':
            BotLogger.log("Manual $rt acknowledged; character claims are available again.", preset_name, "CLAIM")
            client.loop.create_task(retry_manual_rt_pending_claims())

    async def send_rt_command(channel, source='automated'):
        """Send one restore command and apply the shared successful-restore transition."""
        sent_message_id = None
        if client.rt_in_command_channel:
            # Alts that snipe in someone else's channel keep their $rt in their
            # own command channel, away from a forcedivorce sent at the same time.
            command_channel = await _resolve_administrative_command_channel(channel)
            if command_channel is not None and command_channel is not channel:
                BotLogger.log(
                    f"Sending $rt in the command channel (#{getattr(command_channel, 'name', command_channel.id)}).",
                    preset_name, "INFO",
                )
                channel = command_channel

        def record_sent(message):
            nonlocal sent_message_id
            sent_message_id = getattr(message, 'id', None)
            begin_rt_command_in_flight(message, source)

        acknowledged = await send_mudae_reaction_command(
            channel,
            f"{client.mudae_prefix}rt",
            on_sent=record_sent,
        )
        if acknowledged:
            apply_rt_acknowledgement(source=source)
        else:
            clear_rt_command_in_flight(sent_message_id)
        return acknowledged

    async def guarded_click(target, *, return_interaction=False):
        if client.is_paused or is_maintenance_active():
            return False
        interaction = await target.click()
        return interaction if return_interaction else True

    def _request_sphere_quota_recheck():
        """Reconcile exhausted provisional sphere usage through the status loop."""
        client._sphere_quota_recheck_requested = True
        request_status_refresh({"points"}, reason="sphere-quota-exhausted", urgent=True)

    def _sphere_cap_refill_elapsed():
        """Return whether an authoritative cap has outlived its known refill."""
        budget = client.sphere_button_budget
        refill_at = client.sphere_game_refill_at_utc
        return (
            budget.limit is not None
            and budget.clicked is not None
            and budget.clicked >= budget.limit
            and not budget.pending
            and refill_at is not None
            and datetime.datetime.now(timezone.utc) >= refill_at
        )

    async def click_character_sphere(msg, button, interaction_key, emoji_name, character_name, *, is_snipe=False):
        """Sphere delivery has no Kakera +amount ($k) confirmation contract."""
        budget = client.sphere_button_budget
        stale_cap_probe = False
        quota_free = normalize_character_sphere_emoji(emoji_name).casefold() in SPHERE_QUOTA_FREE_EMOJIS
        # The daily refill resets the buttons too, and a long roll batch can
        # run past it before the next $tu.
        if budget.expire_at_refill(datetime.datetime.now(timezone.utc)):
            BotLogger.log(
                f"Daily sphere refill passed; sphere buttons count from 0/{budget.limit} until the next $tu.",
                preset_name, "INFO",
            )
        # Clicks waiting for $tu are only a guess: some never count. On this
        # account's own roll Mudae shows the sphere only while the quota has
        # room, so only a cap confirmed by $tu may hold the click back there.
        own_roll = not is_snipe
        has_room = budget.confirmed_available if own_roll else budget.available
        if not quota_free and not has_room:
            # Pending reservations make the cap provisional, and a confirmed
            # cap whose known refill already elapsed needs the same $tu. Ask
            # once per episode; the next successful budget.observe re-arms it.
            if not getattr(client, "_sphere_quota_recheck_requested", False) and (
                budget.pending or _sphere_cap_refill_elapsed()
            ):
                _request_sphere_quota_recheck()
            # Mudae stops showing sphere buttons once the quota is used up, so
            # a sphere under a cap confirmed by an older $tu means the quota
            # reset on a schedule the bot does not know. Probe it with one
            # click per window instead of ignoring spheres until a restart.
            now_mono = time.monotonic()
            if (own_roll or not budget.pending) and now_mono >= getattr(client, "_sphere_stale_cap_probe_after", 0.0):
                client._sphere_stale_cap_probe_after = now_mono + SPHERE_STALE_CAP_PROBE_SECONDS
                stale_cap_probe = True
                BotLogger.log(
                    f"{emoji_name} on {character_name} while the last $tu said "
                    f"{budget.clicked}/{budget.limit} sphere buttons; the quota probably reset, clicking it.",
                    preset_name, "INFO",
                )
            else:
                BotLogger.log(
                    f"Skipping {emoji_name} on {character_name}: sphere button quota is used up "
                    f"({budget.clicked}/{budget.limit}, {len(budget.pending)} click(s) waiting for $tu).",
                    preset_name, "INFO",
                )
                client.kakera_interaction_ledger.release(interaction_key)
                return False
        if client.is_paused or is_maintenance_active():
            client.kakera_interaction_ledger.release(interaction_key)
            return False
        if not quota_free:
            budget.reserve(interaction_key, datetime.datetime.now(timezone.utc))
            if not budget.available and not getattr(client, "_sphere_quota_recheck_requested", False):
                _request_sphere_quota_recheck()
        if stale_cap_probe:
            # Let the next $tu replace the stale cap with the real count.
            _request_sphere_quota_recheck()
        try:
            try:
                interaction = await guarded_click(button, return_interaction=True)
            except Exception as error:
                if not is_ambiguous_component_interaction_error(error):
                    raise
                interaction = None
            if interaction is False or getattr(interaction, "successful", None) is False:
                budget.cancel(interaction_key)
                client.kakera_interaction_ledger.mark_terminal(interaction_key, state="rejected")
                BotLogger.log(f"{emoji_name} interaction rejected for {character_name}.", preset_name, "WARN")
                return False
            # A Discord acknowledgement proves delivery, not a sphere reward.
            # Reserve quota until the next authoritative $tu, and never retry
            # a delivered/ambiguous logical button for lack of a Kakera result.
            client.kakera_interaction_ledger.mark_terminal(interaction_key, state="sent-unverified")
            BotLogger.log(
                f"Sphere click sent: {character_name} [{emoji_name}]; usage will be checked with the next $tu.",
                preset_name, "INFO",
            )
            return True
        except asyncio.CancelledError:
            # Cancellation can arrive after dispatch too; retain the reservation.
            client.kakera_interaction_ledger.mark_terminal(interaction_key, state="sent-ambiguous")
            raise
        except Exception:
            budget.cancel(interaction_key)
            client.kakera_interaction_ledger.release(interaction_key)
            raise

    def register_kakera_result_waiter(emoji_name):
        """Register before clicking so a fast account-specific result cannot be missed."""
        key = str(emoji_name or "").rstrip("2").casefold()
        waiter = client.loop.create_future()
        client._kakera_result_waiters.setdefault(key, set()).add(waiter)
        return key, waiter

    def discard_kakera_result_waiter(key, waiter):
        waiters = client._kakera_result_waiters.get(key)
        if waiters is not None:
            waiters.discard(waiter)
            if not waiters:
                client._kakera_result_waiters.pop(key, None)
        if not waiter.done():
            waiter.cancel()

    def resolve_kakera_result_waiters(emoji_name, amount):
        key = str(emoji_name or "").rstrip("2").casefold()
        waiters = client._kakera_result_waiters.pop(key, set())
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result(amount)
        return bool(waiters)

    async def click_kakera_with_confirmation(
        channel,
        msg,
        button,
        *,
        custom_id,
        position,
        emoji_name,
        character_name,
        is_mk_roll=False,
        is_snipe=False,
        allow_special_purple=False,
    ):
        """Retry an enabled Kakera button only while this account has no result."""
        if kakera_click_details(msg, button, is_mk_roll=is_mk_roll, is_snipe=is_snipe, allow_special_purple=allow_special_purple) is None:
            return False
        interaction_key = kakera_interaction_key(msg.id, position, emoji_name)
        if not client.kakera_interaction_ledger.begin(interaction_key):
            BotLogger.log(
                f"Kakera duplicate skipped: message={getattr(msg, 'id', None)} "
                f"position={position} emoji={emoji_name}.",
                preset_name,
                "DEBUG",
                client,
            )
            return False

        terminal = False
        if is_character_sphere_emoji(emoji_name):
            return await click_character_sphere(
                msg, button, interaction_key, emoji_name, character_name, is_snipe=is_snipe,
            )
        power_token = None
        power_cost = 0
        is_purple = str(emoji_name or "").rstrip("2").casefold() == "kakerap"
        attempt_limit = 3 if is_purple else 2
        label = "Purple Kakera" if is_purple else str(emoji_name or "Kakera")
        current_button = button
        waiter_key, waiter = register_kakera_result_waiter(emoji_name)
        try:
            rejection_revision = getattr(client, "_kakera_rejection_revision", 0)
            for attempt in range(attempt_limit):
                if waiter.done():
                    client.kakera_interaction_ledger.mark_terminal(interaction_key, state="confirmed", custom_id=custom_id)
                    terminal = True
                    return True
                # A Mudae refusal means the power estimate was wrong; the retry
                # may refill with $dk, which is what actually unblocks clicking.
                refused_since = getattr(client, "_kakera_rejection_revision", 0) != rejection_revision
                rejection_revision = getattr(client, "_kakera_rejection_revision", 0)
                cancel_kakera_power_click(power_token)
                power_token = None
                power_cost = await prepare_kakera_click(
                    msg, current_button, is_mk_roll=is_mk_roll, is_snipe=is_snipe,
                    allow_special_purple=allow_special_purple, allow_refill=attempt == 0 or refused_since,
                )
                if power_cost is None:
                    return False
                power_token = reserve_kakera_power_click(emoji_name, power_cost) if power_cost > 0 else None
                interaction_ack_missing = False
                try:
                    if not await guarded_click(current_button):
                        return False
                except Exception as error:
                    if not is_ambiguous_component_interaction_error(error):
                        raise
                    # discord.py-self documents this timeout as ambiguous: the
                    # interaction request was sent and may already have worked.
                    # Never double-click it blindly. Wait for Mudae's account-
                    # specific result and reconcile power with a fresh $tu if
                    # the gateway acknowledgement was the only missing event.
                    if _mobile_runtime_stop_event.is_set():
                        return False
                    interaction_ack_missing = True
                try:
                    amount = await asyncio.wait_for(asyncio.shield(waiter), timeout=2.5)
                    client.kakera_interaction_ledger.mark_terminal(
                        interaction_key,
                        state="confirmed",
                        custom_id=custom_id,
                    )
                    terminal = True
                    BotLogger.log(
                        f"{label} confirmed for {character_name} (+{amount}).",
                        preset_name,
                        "KAKERA",
                    )
                    return True
                except asyncio.TimeoutError:
                    if interaction_ack_missing:
                        client.kakera_interaction_ledger.mark_terminal(
                            interaction_key,
                            state="sent-ambiguous",
                            custom_id=custom_id,
                        )
                        terminal = True
                        request_status_refresh(
                            {"power"},
                            reason="kakera-interaction-ambiguous",
                            urgent=True,
                        )
                        BotLogger.log(
                            f"{label} interaction was sent for {character_name}, but Discord "
                            "did not return an acknowledgement. Power will be verified with $tu.",
                            preset_name,
                            "WARN",
                        )
                        return True

                if attempt >= attempt_limit - 1 or not await active_delay(0.35):
                    break
                try:
                    refreshed = await channel.fetch_message(msg.id)
                    if not hasattr(refreshed, "embeds"):
                        refreshed.embeds = msg.embeds
                    msg = refreshed
                    current_button = find_refreshed_component_button(
                        msg.components,
                        custom_id=custom_id,
                        position=position,
                        emoji_name=emoji_name,
                    )
                except Exception:
                    current_button = None
                if waiter.done():
                    continue
                if current_button is None or getattr(current_button, "disabled", False):
                    break
                BotLogger.log(
                    f"{label} was not confirmed for {character_name}; retrying "
                    f"({attempt + 2}/{attempt_limit}).",
                    preset_name,
                    "WARN",
                )

            BotLogger.log(
                f"{label} was not confirmed for {character_name} after {attempt_limit} attempts.",
                preset_name,
                "WARN",
            )
            return False
        finally:
            confirmed = waiter.done() and not waiter.cancelled()
            if not terminal and confirmed:
                client.kakera_interaction_ledger.mark_terminal(interaction_key, state="confirmed", custom_id=custom_id)
                terminal = True
            discard_kakera_result_waiter(waiter_key, waiter)
            if not terminal:
                cancel_kakera_power_click(power_token)
                client.kakera_interaction_ledger.release(interaction_key)
            elif confirmed and power_cost > 0 and str(emoji_name).rstrip("2").casefold() not in ("kakerad", "kakerac"):
                client._last_paid_kakera_result_monotonic = time.monotonic()
                # Dark rewards may refund power and a Chaos kakeraC may still
                # be settling its bonus/discount evidence; their status
                # reconciliation must settle first. Other paid results can
                # refill immediately.
                await refill_dk_if_needed(channel, power_cost)

    async def guarded_reaction(message, emoji):
        if client.is_paused or is_maintenance_active():
            return False
        await message.add_reaction(emoji)
        return True

    async def active_delay(seconds):
        return await pause_interruptible_sleep(client, seconds, abort_on_pause=True)

    async def snipe_delay_wait(seconds):
        """Wait a configured snipe delay; 0 claims at once, without the humanizing jitter."""
        if seconds <= 0:
            return await active_delay(0)
        return await active_delay(seconds + random.uniform(0.05, 0.25))

    def schedule_snipe_chat_message(channel, messages, label):
        """Send a snipe chat message after Snipe Chat Delay without holding up claims or clicks."""
        low, high = getattr(client, "snipe_chat_delay_range", (2.0, 5.0))

        async def send_later():
            try:
                if await active_delay(random.uniform(low, high)):
                    await guarded_send(channel, random.choice(messages))
            except Exception as e:
                BotLogger.log(f"{label} failed: {e}", preset_name, "ERROR")

        tasks = getattr(client, "_snipe_chat_tasks", None)
        if tasks is None:
            tasks = client._snipe_chat_tasks = set()
        task = client.loop.create_task(send_later())
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def series_wishlist_matches(message, series, known_self_roll=None):
        if not client.series_snipe_mode or not client.series_wishlist:
            return False
        if not any(entry in series for entry in client.series_wishlist):
            return False
        if not client.series_snipe_only_self_rolls:
            return True
        if known_self_roll is not None:
            return bool(known_self_roll)

        owner_id, owner_name = await detect_roll_owner(client, message)
        client_names = {
            str(getattr(client.user, "name", "") or "").lower(),
            str(getattr(client.user, "display_name", "") or "").lower(),
        }
        return owner_id == client.user.id or bool(owner_name and owner_name in client_names)

    def bot_may_use_rt() -> bool:
        # With auto $rt off the player sends $rt by hand; the claim after it
        # still goes through the manual $rt acknowledgement path.
        return client.rt_available and restore_rule_now()[0]

    def is_character_snipe_allowed(is_external_snipe: bool = False) -> bool:
        refresh_predicted_claim_and_rt()

        rt_usable = bot_may_use_rt() and not (is_external_snipe and client.rt_only_self_rolls)
        return client.claim_right_available or rt_usable or rt_command_in_flight('manual')

    def refresh_predicted_claim_and_rt():
        """Use known cooldown deadlines during long rolls without waiting for another $tu."""
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        advance_predicted_reset_cycles(now_utc)
        if (
            not client.claim_right_available
            and client.next_claim_reset_at_utc
            and now_utc >= client.next_claim_reset_at_utc - datetime.timedelta(seconds=0.5)
        ):
            client.claim_right_available = True
            client.claim_cooldown_until_utc = None
            client._claim_reset_refresh_requested = True
            BotLogger.log(
                "Predicted claim reset reached. Claims are enabled from the local reset anchor.",
                preset_name,
                "CHECK",
            )

        if (
            not client.rt_available
            and client.rt_available_at_utc
            and now_utc >= client.rt_available_at_utc
        ):
            client.rt_available = True
            client.rt_available_at_utc = None
            mark_status_dirty(client, {"rt"}, reason="predicted-rt-reset")
            BotLogger.log(
                "Predicted $rt reset reached. RT is available for new claim targets.",
                preset_name,
                "CHECK",
            )

    def is_key_mode_kakera_only() -> bool:
        refresh_predicted_claim_and_rt()
        return client.key_mode and not client.claim_right_available and not client.rt_available

    def is_kakera_reaction_allowed(*, is_free_purple=False) -> bool:
        if is_free_purple and client.collect_purple_kakera:
            return True
        now = datetime.datetime.now(datetime.timezone.utc)
        # Unknown readiness is not a rejection; paid clicks still need known,
        # sufficient power in prepare_kakera_click.
        if client.kakera_react_available is not False: return True
        if client.kakera_react_cooldown_until_utc and now >= client.kakera_react_cooldown_until_utc:
            client.kakera_react_available = True
            client.kakera_react_cooldown_until_utc = None
            return True
        return False

    def mark_dk_power_changed():
        client.dk_power_revision += 1

    def get_regenerated_dk_power():
        p = client.current_dk_power
        if p is None:
            return None
        if not hasattr(client, 'last_dk_power_update_utc'): return p
        now = datetime.datetime.now(datetime.timezone.utc)
        el = int((now - client.last_dk_power_update_utc).total_seconds() / 180)
        if el > 0:
            # Regeneration stops at the configured maximum but never lowers
            # a higher power that $tu reported.
            p = max(p, min(client.max_dk_power, p + el))
            client.current_dk_power = p
            mark_dk_power_changed()
            client.last_dk_power_update_utc += datetime.timedelta(minutes=3 * el)
        return p

    def get_current_dk_power():
        return client.kakera_power_ledger.available_power(get_regenerated_dk_power())

    def reserve_kakera_power_click(emoji_name, cost):
        token = client.kakera_power_ledger.reserve(emoji_name, cost)
        mark_dk_power_changed()
        schedule_external_kakera_power_reconcile()
        return token

    def cancel_kakera_power_click(token):
        if token is None or not client.kakera_power_ledger.cancel(token):
            return False
        mark_dk_power_changed()
        if not client.kakera_power_ledger.has_pending:
            cancel_external_kakera_power_reconcile()
        return True

    def confirm_kakera_power_click(emoji_name):
        cost = client.kakera_power_ledger.confirm(emoji_name)
        if cost is None:
            return None
        base_power = get_regenerated_dk_power()
        if base_power is not None:
            client.current_dk_power = max(0, base_power - cost)
        mark_dk_power_changed()
        if not client.kakera_power_ledger.has_pending:
            cancel_external_kakera_power_reconcile()
        return cost

    def should_auto_refill_dk(current_power, required_power):
        if (
            time.monotonic() < client._confirmed_kakera_c_discount_until
            or ("power" in status_dirty_fields(client)
                and "chaos-kakera-discount" in status_refresh_reasons(client))
        ):
            # Let the Chaos bonus settle before spending a refill; then use
            # Mudae's authoritative power rather than guessing the refund.
            return False
        return should_refill_kakera_power(
            current_power,
            required_power,
            power_is_confirmed=not client.kakera_power_ledger.has_pending,
            configured_trigger=client.auto_dk_min_power,
        )

    async def refill_dk_if_needed(channel, required_power):
        """Refill from settled power while the caller owns the Kakera action lock."""
        current_power = get_current_dk_power()
        if not (client.auto_dk_enabled and client.dk_power_management and client.dk_stock_count > 0
                and should_auto_refill_dk(current_power, required_power)):
            return False
        if time.monotonic() < getattr(client, "_dk_refused_until", 0.0):
            return False
        trigger = client.auto_dk_min_power or required_power
        try:
            # Right after a paid click Mudae is still settling that reaction; a $dk sent in the same
            # instant can be refused. Give it a moment (only when a refill is actually needed).
            settle = DK_SETTLE_SECONDS - (time.monotonic() - getattr(client, "_last_paid_kakera_result_monotonic", -1e9))
            if settle > 0 and not await active_delay(settle + random.uniform(0.02, 0.15)):
                return False
            for attempt in range(len(DK_RETRY_DELAYS) + 1):
                BotLogger.log(
                    f"DK: Activating. ({current_power}% < {trigger}%)" + (f" Retry {attempt}." if attempt else ""),
                    preset_name, "KAKERA",
                )
                command_channel = _get_command_channel() or channel
                sent = await guarded_send(command_channel, f"{client.mudae_prefix}dk")
                if not sent:
                    return False
                reply, reported_power = await dk_reply(sent, command_channel)
                if reply == "prompt":
                    # Mudae only asks when the real power still covers a reaction.
                    still_wanted = reported_power is None or should_refill_kakera_power(
                        reported_power, required_power,
                        power_is_confirmed=True, configured_trigger=client.auto_dk_min_power,
                    )
                    if not await guarded_send(command_channel, "y" if still_wanted else "n"):
                        return False
                    if still_wanted:
                        break
                    client.current_dk_power = reported_power
                    client.kakera_power_ledger.clear()
                    mark_dk_power_changed()
                    client.last_dk_power_update_utc = datetime.datetime.now(timezone.utc)
                    client.kakera_react_available = True
                    client.kakera_react_cooldown_until_utc = None
                    BotLogger.log(
                        f"DK: Mudae reports {reported_power}% power, enough to react. Keeping $dk.",
                        preset_name, "KAKERA",
                    )
                    return False
                if reply == "accepted":
                    break
                if attempt == len(DK_RETRY_DELAYS):
                    client._dk_refused_until = time.monotonic() + DK_REFUSED_PAUSE_SECONDS
                    BotLogger.log(
                        f"DK: Mudae refused $dk {attempt + 1} times; trying again in {DK_REFUSED_PAUSE_SECONDS:.0f}s.",
                        preset_name, "WARN",
                    )
                    return False
                BotLogger.log("DK: Mudae refused $dk; retrying shortly.", preset_name, "WARN")
                if not await active_delay(DK_RETRY_DELAYS[attempt] + random.uniform(0.02, 0.15)):
                    return False
            client.dk_stock_count = max(0, client.dk_stock_count - 1)
            client.current_dk_power = client.max_dk_power
            client.kakera_power_ledger.clear()
            mark_dk_power_changed()
            client.last_dk_power_update_utc = datetime.datetime.now(timezone.utc)
            # $dk refills the power Mudae refused a reaction for.
            client.kakera_react_available = True
            client.kakera_react_cooldown_until_utc = None
            request_status_refresh({"power"}, reason="auto-dk-used")
            return True
        except Exception as error:
            BotLogger.log(f"DK refill failed: {error}", preset_name, "ERROR")
            return False

    async def dk_reply(sent, channel):
        """Wait briefly for Mudae's answer to our $dk.

        Returns ("refused", None) for a stop sign or a busy command slot,
        ("prompt", power) when Mudae asks for confirmation, and
        ("accepted", None) when nothing objects in time.
        """
        message_id = getattr(sent, "id", None)
        client._dk_last_reply = ""
        if message_id is None:
            return "accepted", None
        if message_id in client._recent_mudae_command_rejections:
            client._recent_mudae_command_rejections.pop(message_id, None)
            return "refused", None
        loop = asyncio.get_running_loop()
        rejected = loop.create_future()
        answered = loop.create_future()
        client._mudae_command_reject_waiters[message_id] = rejected
        client._dk_reply_waiter = (getattr(channel, "id", None), answered)
        try:
            done, _pending = await asyncio.wait(
                {rejected, answered}, timeout=DK_REJECT_WINDOW_SECONDS,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if answered in done:
                return answered.result()
            if rejected in done:
                return "refused", None
            return "accepted", None
        finally:
            client._mudae_command_reject_waiters.pop(message_id, None)
            client._recent_mudae_command_rejections.pop(message_id, None)
            client._dk_reply_waiter = None
            for waiter in (rejected, answered):
                if not waiter.done():
                    waiter.cancel()

    def observe_dk_reply(message):
        """Resolve a pending $dk with Mudae's confirmation prompt or busy notice."""
        pending = getattr(client, "_dk_reply_waiter", None)
        if pending is None:
            return
        channel_id, waiter = pending
        if waiter.done() or getattr(getattr(message, "author", None), "id", None) != TARGET_BOT_ID:
            return
        if getattr(getattr(message, "channel", None), "id", None) != channel_id:
            return
        text = str(getattr(message, "content", "") or "").casefold()
        client._dk_last_reply = text
        if "dky" in text:
            power = re.search(r"\((\d+)\s*%\)", text)
            waiter.set_result(("prompt", int(power.group(1)) if power else None))
        elif "$exit" in text:
            waiter.set_result(("refused", None))

    def chaos_kakera_discount_reported(content):
        text = str(content or "").replace("*", "").replace("_", "")
        return re.search(REGEX_PATTERNS["CHAOS_POWER_DISCOUNT"], text, re.IGNORECASE) is not None

    def consume_chaos_kakera_discount():
        """Mark power dirty once for this account's reported Chaos discount."""
        client._confirmed_kakera_c_discount_until = 0.0
        mark_dk_power_changed()
        request_status_refresh({"power"}, reason="chaos-kakera-discount", urgent=True)
        BotLogger.log(
            "Chaos kakera power discount reported; requesting an authoritative power refresh.",
            preset_name,
            "KAKERA",
        )

    def get_kakera_action_lock():
        if client._kakera_action_lock is None:
            client._kakera_action_lock = asyncio.Lock()
        return client._kakera_action_lock

    def is_maintenance_active() -> bool:
        if client.maintenance_until is None: return False
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        if now_utc >= client.maintenance_until:
            client.maintenance_until = None
            client._post_maintenance_inactivity_needed = True
            client._post_maint_last_msg_utc = None
            BotLogger.log("Maintenance period ended. Waiting for channel inactivity before resuming.", preset_name, "INFO")
            return False
        return True

    def update_dynamic_thresholds():
        now_utc = datetime.datetime.now(timezone.utc)
        round_num, total_rounds = dynamic_claim_round(
            client.claim_interval,
            client.next_claim_reset_at_utc,
            now_utc,
        )

        previous_round = getattr(client, "_dynamic_claim_round", None)
        previous_deadline = getattr(client, "_dynamic_claim_cycle_deadline_utc", None)
        verified_new_cycle = bool(getattr(client, "_dynamic_claim_cycle_reset_verified", False))
        if previous_round is not None:
            same_cycle = same_claim_cycle_deadline(
                previous_deadline,
                getattr(client, "next_claim_reset_at_utc", None),
            )
            # Rounded self-$tu timers can refine a boundary by a minute. They
            # must not make a cooldown revisit an earlier dynamic round. A
            # deadline further away is a new cycle, even if the old rounded
            # deadline is still a few seconds ahead. A verified successful
            # claim is the authoritative new-cycle signal.
            if same_cycle and not verified_new_cycle:
                round_num = max(previous_round, round_num)
        client._dynamic_claim_round = round_num
        client._dynamic_claim_cycle_deadline_utc = getattr(client, "next_claim_reset_at_utc", None)
        client._dynamic_claim_cycle_reset_verified = False

        active_threshold = None
        if hasattr(client, 'claim_rounds_thresholds') and client.claim_rounds_thresholds:
            for rt in client.claim_rounds_thresholds:
                if rt.get("round") == round_num:
                    active_threshold = rt
                    break

        old_min_kakera = client.min_kakera
        old_max_claim_rank = client.max_claim_rank
        old_max_like_rank = client.max_like_rank

        if active_threshold:
            client.min_kakera = int(active_threshold.get("min_kakera", client.base_min_kakera))
            client.max_claim_rank = int(active_threshold.get("max_claim_rank", client.base_max_claim_rank))
            client.max_like_rank = int(active_threshold.get("max_like_rank", client.base_max_like_rank))
        else:
            client.min_kakera = client.base_min_kakera
            client.max_claim_rank = client.base_max_claim_rank
            client.max_like_rank = client.base_max_like_rank

        if client.current_min_kakera_for_roll_claim != 0:
            client.current_min_kakera_for_roll_claim = client.min_kakera

        signature = (round_num, client.min_kakera, client.max_claim_rank, client.max_like_rank)
        if signature != getattr(client, "_last_dynamic_threshold_signature", None):
            client._last_dynamic_threshold_signature = signature
            override_status = "Overrides applied" if active_threshold else "Base settings active"
            round_override = active_threshold.get("min_kakera") if active_threshold and "min_kakera" in active_threshold else "none"
            BotLogger.log(
                f"Claim Thresholds: Base Min Kakera: {client.base_min_kakera} | Active Round: {round_num}/{total_rounds} | "
                f"Round Min Kakera Override: {round_override} | Effective Min Kakera: {client.min_kakera} | "
                f"Max Claim Rank: {client.max_claim_rank} | Max Like Rank: {client.max_like_rank} ({override_status})",
                preset_name, "RESET"
            )

    def basic_panic_claim_fallback_active(now_utc=None):
        """Whether the configured final-hour panic fallback may relax value filtering."""
        return basic_panic_claim_fallback_is_active(
            enabled=getattr(client, "snipe_ignore_min_kakera_reset", False),
            claim_right_available=getattr(client, "claim_right_available", False),
            next_claim_reset_at_utc=getattr(client, "next_claim_reset_at_utc", None),
            now_utc=now_utc,
        )

    async def scheduled_roll_task(channel):
        BotLogger.log(f"Scheduled roll mode active. Times: {client.scheduled_roll_times}", preset_name, "INFO")
        while not client.is_closed():
            try:
                if client.is_paused:
                    await pause_interruptible_sleep(client, 1)
                    continue
                now = datetime.datetime.now()
                min_wait = float('inf')
                next_time = None
                for t_str in client.scheduled_roll_times:
                    try:
                        pts = t_str.strip().split(':')
                        target = now.replace(hour=int(pts[0]), minute=int(pts[1]) if len(pts)>1 else 0, second=int(pts[2]) if len(pts)>2 else 0, microsecond=0)
                        if target <= now: target += datetime.timedelta(days=1)
                        wait = (target - now).total_seconds()
                        if wait < min_wait:
                            min_wait, next_time = wait, target
                    except (ValueError, IndexError): pass
                if next_time is None:
                    await pause_interruptible_sleep(client, 60)
                    continue
                BotLogger.log(f"Next scheduled roll at {next_time.strftime('%H:%M:%S' if next_time.second else '%H:%M')} (in {min_wait/60:.1f}m)", preset_name, "RESET")
                if not await active_delay(min_wait):
                    continue

                if client.is_paused or is_maintenance_active() or is_inactive_hour(): continue
                BotLogger.log("Executing scheduled roll.", preset_name, "INFO")
                client.scheduled_roll_due = True
                if client._immediate_check_event: client._immediate_check_event.set()
            except asyncio.CancelledError: break
            except Exception as e:
                BotLogger.log(f"Scheduled roll error: {e}", preset_name, "ERROR")
                await pause_interruptible_sleep(client, 60)

    def _activate_slash_fallback():
        client.slash_fallback_active = True
        client.slash_retry_at = time.monotonic() + 60.0

    def _slash_ready():
        if not client.use_slash_rolls:
            return False
        if client.slash_fallback_active:
            if time.monotonic() < client.slash_retry_at:
                return False
            client.slash_fallback_active = False
            client.slash_fail_streak = 0
            client.mudae_slash_cache.clear()
            BotLogger.log("Retrying slash commands after temporary text fallback.", preset_name, "INFO")
        return True

    async def _fetch_mudae_slash_commands(channel):
        guild = getattr(channel, 'guild', None)
        if not guild: return None
        ckey = (guild.id, channel.id)
        if ckey in client.mudae_slash_cache: return client.mudae_slash_cache[ckey]
        http = getattr(client, "http", None)
        if not http or Route is None: return None
        commands_map = {}
        denied_status = None
        try:
            route = Route("GET", "/channels/{channel_id}/application-commands/search", channel_id=channel.id)
            resp = await http.request(route, params={"type": 1, "application_id": str(TARGET_BOT_ID), "limit": 25})
            cmd_list = resp.get("application_commands", []) if isinstance(resp, dict) else (resp if isinstance(resp, list) else [])
            for cmd in cmd_list:
                name = str(cmd.get("name", "")).lower()
                if name: commands_map[name] = cmd
            if commands_map:
                client.mudae_slash_cache[ckey] = commands_map
                return commands_map
        except discord.HTTPException as e:
            # The channel search can be refused while the server's command
            # index still works, so try the index before giving up.
            if getattr(e, 'status', 0) in (401, 403):
                denied_status = e.status
        except Exception: pass
        try:
            route = Route("GET", "/guilds/{guild_id}/application-command-index", guild_id=guild.id)
            resp = await http.request(route)
            cmd_list = resp.get("application_commands", []) if isinstance(resp, dict) else (resp if isinstance(resp, list) else [])
            for cmd in cmd_list:
                if str(cmd.get("application_id", "")) == str(TARGET_BOT_ID):
                    name = str(cmd.get("name", "")).lower()
                    if name: commands_map[name] = cmd
            if commands_map:
                client.mudae_slash_cache[ckey] = commands_map
                return commands_map
        except Exception: pass
        if denied_status is not None:
            BotLogger.log(f"Slash: Cannot access commands in #{channel.name} (HTTP {denied_status}). Check 'Use Application Commands' permission.", preset_name, "ERROR")
        return None

    def _check_slash_permissions(channel) -> tuple:
        g = getattr(channel, 'guild', None)
        if not g or not g.me: return False, "No guild or me context"
        p = channel.permissions_for(g.me)
        if not p.send_messages: return False, "Missing 'Send Messages' permission"
        if hasattr(p, 'use_application_commands') and not p.use_application_commands: return False, "Missing 'Use Application Commands'"
        if not p.read_messages: return False, "Missing 'View Channel'"
        return True, "OK"

    async def _trigger_mudae_slash(channel, command_text, on_prepared=None, on_sent=None):
        cmd_display = f"/{command_text.strip().lstrip('/')}"
        if client.is_paused or is_maintenance_active(): return False
        if not client.use_slash_rolls: return False
        if not channel or not getattr(channel, "guild", None): return False
        stripped = command_text.strip()
        if not stripped: return False

        can_slash, perm_reason = _check_slash_permissions(channel)
        if not can_slash:
            if not client.slash_fallback_active:
                BotLogger.log(f"Slash {cmd_display}: FAIL - {perm_reason}. Activating text fallback.", preset_name, "ERROR")
                _activate_slash_fallback()
            return False

        now_ts = time.time()
        if client.slash_rate_limited_until and now_ts < client.slash_rate_limited_until: return False
        if client.last_slash_attempt:
            el = now_ts - client.last_slash_attempt
            if el < client.slash_min_interval and not await active_delay(client.slash_min_interval - el):
                return False
        client.last_slash_attempt = time.time()

        if " " in stripped:
            client.mudae_slash_missing.add(f"mixed:{stripped.split(' ', 1)[0].lower()}")
            return False

        base_name = stripped.lstrip("/").lower()
        cmd_map = await _fetch_mudae_slash_commands(channel)
        if not cmd_map or base_name not in cmd_map: return False
        cmd_data = cmd_map[base_name]

        sid = getattr(client.ws, "session_id", None) or client.mudae_session_id
        if not sid: return False
        nonce_val = str(time_snowflake(datetime.datetime.now(datetime.timezone.utc)))
        payload = {
            "type": 2, "application_id": str(TARGET_BOT_ID), "guild_id": str(channel.guild.id),
            "channel_id": str(channel.id), "session_id": sid, "nonce": nonce_val,
            "analytics_location": "slash_ui",
            "data": {
                "version": str(cmd_data.get("version", "")), "id": str(cmd_data.get("id", "")),
                "name": cmd_data.get("name"), "type": cmd_data.get("type", 1), "attachments": [],
                "application_command": {
                    "id": str(cmd_data.get("id", "")), "application_id": str(TARGET_BOT_ID),
                    "version": str(cmd_data.get("version", "")), "type": cmd_data.get("type", 1),
                    "name": cmd_data.get("name"), "description": cmd_data.get("description", ""),
                    "dm_permission": cmd_data.get("dm_permission", True), "options": cmd_data.get("options", []),
                    "name_localized": cmd_data.get("name", ""), "description_localized": cmd_data.get("description", "")
                }
            }
        }
        try:
            if client.is_paused or is_maintenance_active(): return False

            async def post_interaction():
                # Discord may successfully accept an interaction while returning
                # an empty payload. The command was sent as long as this request
                # completed without raising; do not treat that payload as False.
                if on_prepared is not None:
                    on_prepared({
                        "mode": "slash",
                        "command_name": base_name,
                        "nonce": nonce_val,
                        "sent_at_utc": datetime.datetime.now(datetime.timezone.utc),
                    })
                await client.http.request(Route("POST", "/interactions"), json=payload)
                return True

            if not await paced_mudae_action(
                post_interaction
            ):
                return False
            if on_sent is not None:
                on_sent({
                    "mode": "slash",
                    "nonce": nonce_val,
                    "sent_at_utc": datetime.datetime.now(datetime.timezone.utc),
                })
            client.slash_fail_streak = 0
            client.slash_rate_limited_until = 0.0
            return True
        except discord.HTTPException as e:
            if getattr(e, "retry_after", None):
                client.slash_rate_limited_until = time.time() + min(e.retry_after, client.slash_max_backoff)
                if not await active_delay(e.retry_after):
                    return False
            elif getattr(e, "status", 0) in (401, 403):
                BotLogger.log(f"Slash {cmd_display}: FAIL - HTTP {e.status} (Permission Denied). Switching to text fallback.", preset_name, "ERROR")
                _activate_slash_fallback()
            client.slash_fail_streak += 1
        except Exception:
            client.slash_fail_streak += 1
        client.mudae_slash_cache.pop((channel.guild.id, channel.id), None)
        if client.slash_fail_streak >= client.slash_fail_threshold and not client.slash_fallback_active:
            _activate_slash_fallback()
            BotLogger.log(f"Slash: {client.slash_fail_streak} failures. Switching to text commands ({client.mudae_prefix}).", preset_name, "WARN")
        return False

    async def send_roll_command(channel, command_name, pending_operation=None, on_sent=None,
                                logical_roll_cycle_id=None, expected_reset_boundary_utc=None):
        # Share the board lock so bonus/MK rolls cannot interrupt a live puzzle.
        if client._sphere_game_lock is None:
            client._sphere_game_lock = asyncio.Lock()
        async with client._sphere_game_lock:
            if (expected_reset_boundary_utc is not None
                    and datetime.datetime.now(timezone.utc) >= expected_reset_boundary_utc):
                return False
            if channel.id != client.target_channel_id:
                channel = client.get_channel(client.target_channel_id) or client._main_channel or channel
            cmd = (command_name or "").strip().lstrip('/')
            if not cmd or client.is_paused or client.key_limit_hit or is_maintenance_active(): return False
            # The send-end path and the later character result can both observe a
            # boundary race.  Keep the correlation token on the client so those
            # observations can be idempotently attributed to one command.
            client._last_automation_roll_command_token = None
            owner_id = client.user.id
            owner_name = getattr(client.user, "name", "")
            slash_token = None
            send_start_utc = datetime.datetime.now(timezone.utc)
            boundary_utc = expected_reset_boundary_utc or getattr(client, "roll_reset_at_utc", None)

            def prearm_slash(receipt):
                nonlocal slash_token
                slash_token = client.roll_command_correlation.prearm(
                    channel_id=channel.id,
                    owner_id=owner_id,
                    owner_name=owner_name,
                    command_name=receipt.get("command_name") or cmd,
                    mode="slash",
                    operation=pending_operation,
                    registered_at_utc=receipt.get("sent_at_utc") or send_start_utc,
                    automation_owned=True,
                    logical_roll_cycle_id=logical_roll_cycle_id,
                    expected_reset_boundary_utc=boundary_utc,
                    send_start_utc=send_start_utc,
                )

            def _check_and_track_boundary_origin(token, send_end_time):
                if boundary_utc is not None and logical_roll_cycle_id is not None:
                    dist = abs((send_end_time - boundary_utc).total_seconds())
                    if dist <= ROLL_BOUNDARY_ATTRIBUTION_GUARD_SECONDS or send_start_utc >= (boundary_utc - datetime.timedelta(seconds=ROLL_BOUNDARY_ATTRIBUTION_GUARD_SECONDS)):
                        successor = successor_roll_cycle_id(logical_roll_cycle_id)
                        if successor is not None:
                            successor_state = get_normal_roll_cycle_state(client, successor)
                            client._pending_boundary_roll_origins[token] = {
                                "origin_cycle_id": logical_roll_cycle_id,
                                "affected_cycle_id": successor,
                                "boundary_utc": boundary_utc,
                                "expires_at": time.monotonic() + 15.0,
                                "authoritative_revision_at_registration": getattr(successor_state, "authoritative_revision", 0),
                            }
                            add_provisional_roll_cycle_uncertainty(
                                client,
                                successor,
                                ("pending-boundary-origin", token),
                            )

            def finalize_slash(receipt):
                send_end_utc = datetime.datetime.now(timezone.utc)
                receipt = dict(receipt or {})
                receipt.setdefault("send_end_utc", send_end_utc)
                client.roll_command_correlation.finalize(
                    slash_token, receipt, operation=pending_operation
                )
                client._last_automation_roll_command_token = slash_token
                _check_and_track_boundary_origin(slash_token, send_end_utc)
                if on_sent is not None:
                    on_sent(receipt)

            if effective_slash_rolls() and _slash_ready():
                override = {"w": "wx", "h": "hx", "m": "mx"}.get(cmd.lower(), cmd)
                if await _trigger_mudae_slash(
                    channel,
                    f"/{override}",
                    on_prepared=prearm_slash,
                    on_sent=finalize_slash,
                ):
                    return True
                if slash_token is not None:
                    client.roll_command_correlation.cancel(
                        slash_token, operation=pending_operation
                    )
                # Do not return here if fallback is not yet active. Let it fall through to text commands.
            text_token = client.roll_command_correlation.prearm(
                channel_id=channel.id,
                owner_id=owner_id,
                owner_name=owner_name,
                command_name=cmd,
                mode="text",
                operation=pending_operation,
                automation_owned=True,
                logical_roll_cycle_id=logical_roll_cycle_id,
                expected_reset_boundary_utc=boundary_utc,
                send_start_utc=send_start_utc,
            )
            sent_message = await guarded_send(channel, f"{client.mudae_prefix}{cmd}")
            send_end_utc = datetime.datetime.now(timezone.utc)
            if sent_message:
                receipt = {
                    "mode": "text",
                    "message_id": getattr(sent_message, "id", None),
                    "sent_at_utc": getattr(sent_message, "created_at", None) or send_start_utc,
                    "send_end_utc": send_end_utc,
                }
                client.roll_command_correlation.finalize(
                    text_token, receipt, operation=pending_operation
                )
                client._last_automation_roll_command_token = text_token
                _check_and_track_boundary_origin(text_token, send_end_utc)
                if on_sent is not None:
                    on_sent(receipt)
            else:
                client.roll_command_correlation.cancel(
                    text_token, operation=pending_operation
                )
            return sent_message

    async def wait_for_tu_inactivity(channel, *, before_roll=False):
        """Wait until both the configured active period and channel quiet window allow $tu."""
        waited = False
        total_quiet_wait = 0.0
        while True:
            if client.is_paused or is_maintenance_active():
                return False, waited

            if is_inactive_hour():
                wait_seconds = max(1.0, seconds_until_active())
                BotLogger.log(
                    f"$tu deferred by inactive hours for {wait_seconds / 60:.1f}m.",
                    preset_name,
                    "RESET",
                )
                waited = True
                if not await active_delay(wait_seconds):
                    return False, waited
                continue

            quiet_seconds = (
                max(0.0, float(client.humanization_inactivity_seconds))
                if client.humanization_enabled
                else 0.0
            )
            if quiet_seconds <= 0:
                return True, waited

            try:
                last_message = None
                # Key mode: the other accounts of this profile roll on their own; their
                # messages never make this account wait for a quiet channel.
                siblings = sibling_user_ids() if before_roll and getattr(client, "key_mode", False) else set()
                async for recent_message in channel.history(limit=15 if before_roll else 1):
                    if before_roll:
                        author_id = getattr(getattr(recent_message, "author", None), "id", None)
                        self_id = getattr(getattr(client, "user", None), "id", None)
                        if self_id is not None and author_id == self_id:
                            continue
                        if author_id == TARGET_BOT_ID and is_tu_response_for_self(recent_message):
                            continue
                        if siblings:
                            interaction_user = getattr(getattr(recent_message, "interaction", None), "user", None)
                            if _coop.quiet_wait_ignores(True, author_id=author_id,
                                                        interaction_user_id=getattr(interaction_user, "id", None),
                                                        sibling_ids=siblings):
                                continue
                    last_message = recent_message
                    break
                if last_message is None:
                    return True, waited

                created_at = getattr(last_message, "created_at", None)
                if created_at is None:
                    return True, waited
                if created_at.tzinfo is None:
                    created_at = created_at.replace(tzinfo=timezone.utc)
                quiet_for = max(
                    0.0,
                    (datetime.datetime.now(timezone.utc) - created_at).total_seconds(),
                )
                remaining = quiet_seconds - quiet_for
                if remaining <= 0:
                    return True, waited

                if not before_roll and total_quiet_wait >= TU_INACTIVITY_MAX_TOTAL_WAIT_SECONDS:
                    BotLogger.log(
                        f"$tu inactivity check: channel stayed busy for over {int(TU_INACTIVITY_MAX_TOTAL_WAIT_SECONDS)}s; sending anyway.",
                        preset_name,
                        "WARN",
                    )
                    return True, waited

                BotLogger.log(
                    f"$tu inactivity check: waiting {remaining:.1f}s for a quiet channel.",
                    preset_name,
                    "INFO",
                )
                waited = True
                if not await active_delay(remaining + 0.5):
                    return False, waited
                total_quiet_wait += remaining + 0.5
            except Exception as exc:
                BotLogger.log(
                    f"$tu inactivity check unavailable ({type(exc).__name__}); continuing.",
                    preset_name,
                    "DEBUG",
                )
                return True, waited

    async def send_tu_command(channel):
        if client.is_paused or is_maintenance_active(): return False
        def response_already_received():
            future = getattr(client, '_tu_response_future', None)
            return future is not None and future.done() and not future.cancelled()

        async def wait_for_global_tu_slot():
            required, skip_reason = is_tu_still_required(
                client,
                proceed_to_rolls=client.rolling_enabled,
                is_maintenance_fn=is_maintenance_active,
            )
            if not required:
                client._tu_skipped_stale = True
                BotLogger.log(
                    f"Skipping stale queued $tu before pacing; required state already reconciled ({skip_reason}).",
                    preset_name,
                    "DEBUG",
                    client,
                )
                return False
            guild_id = getattr(getattr(channel, "guild", None), "id", None)
            pacing_key = guild_id if guild_id is not None else getattr(channel, "id", None)
            global_wait = _tu_interval_coordinator.reserve(pacing_key, TU_GLOBAL_INTERVAL_SECONDS)
            if global_wait <= 0:
                return True
            BotLogger.log(f"Global $tu pacing: waiting {global_wait:.1f}s for this account's slot.", preset_name, "INFO")
            return await active_delay(global_wait)

        async def wait_for_tu_send_window():
            if response_already_received():
                return False
            required, skip_reason = is_tu_still_required(
                client,
                proceed_to_rolls=client.rolling_enabled,
                is_maintenance_fn=is_maintenance_active,
            )
            if not required:
                client._tu_skipped_stale = True
                BotLogger.log(
                    f"Skipping stale queued $tu before pacing; required state already reconciled ({skip_reason}).",
                    preset_name,
                    "DEBUG",
                    client,
                )
                return False
            ready, _ = await wait_for_tu_inactivity(channel)
            if not ready:
                return False
            while True:
                if response_already_received():
                    return False
                if not await wait_for_global_tu_slot():
                    return False
                ready, inactivity_delayed = await wait_for_tu_inactivity(channel)
                if not ready:
                    return False
                if not inactivity_delayed:
                    return not response_already_received()
                # The reserved global slot expired while channel activity was
                # settling. Reserve a new slot so another account cannot send
                # $tu too close to this one.

        client._tu_in_flight = True
        try:
            required, skip_reason = is_tu_still_required(
                client,
                proceed_to_rolls=client.rolling_enabled,
                is_maintenance_fn=is_maintenance_active,
            )
            if not required:
                client._tu_skipped_stale = True
                BotLogger.log(
                    f"Skipping stale queued $tu; required state already reconciled ({skip_reason}).",
                    preset_name,
                    "DEBUG",
                    client,
                )
                return False
            if _slash_ready():
                for attempt in range(1, 4):
                    if not await wait_for_tu_send_window(): return False
                    required, skip_reason = is_tu_still_required(
                        client,
                        proceed_to_rolls=client.rolling_enabled,
                        is_maintenance_fn=is_maintenance_active,
                    )
                    if not required:
                        client._tu_skipped_stale = True
                        BotLogger.log(
                            f"Skipping stale queued $tu; required state already reconciled ({skip_reason}).",
                            preset_name,
                            "DEBUG",
                            client,
                        )
                        return False
                    BotLogger.log(
                        f"Physical $tu still required: sending command (reason: {skip_reason}).",
                        preset_name,
                        "DEBUG",
                        client,
                    )
                    if getattr(client, "_tu_last_sent_at_utc", None) is None:
                        client._tu_last_sent_at_utc = datetime.datetime.now(timezone.utc)
                    # Before the send: Mudae can answer before it returns.
                    client._own_slash_tu_sent = (getattr(channel, "id", None), time.monotonic())
                    if await _trigger_mudae_slash(channel, "tu"): return True
                    if client.slash_fallback_active: break
                    if attempt < 3 and not await active_delay(5.0): return False
                if not client.slash_fallback_active:
                    _activate_slash_fallback()
                    BotLogger.log("/tu failed after 3 attempts. Switching to text $tu so status tracking can continue.", preset_name, "WARN")
            if not await wait_for_tu_send_window(): return False
            required, skip_reason = is_tu_still_required(
                client,
                proceed_to_rolls=client.rolling_enabled,
                is_maintenance_fn=is_maintenance_active,
            )
            if not required:
                client._tu_skipped_stale = True
                BotLogger.log(
                    f"Skipping stale queued $tu; required state already reconciled ({skip_reason}).",
                    preset_name,
                    "DEBUG",
                    client,
                )
                return False
            BotLogger.log(
                f"Physical $tu still required: sending command (reason: {skip_reason}).",
                preset_name,
                "DEBUG",
                client,
            )
            if getattr(client, "_tu_last_sent_at_utc", None) is None:
                client._tu_last_sent_at_utc = datetime.datetime.now(timezone.utc)
            return await guarded_send(channel, f"{client.mudae_prefix}tu")
        finally:
            client._tu_in_flight = False

    def _get_command_channel():
        configured = getattr(client, "command_channel", None)
        main = getattr(client, "_main_channel", None)
        if configured is not None and (main is None or same_guild(configured, main)):
            return configured
        try:
            if client.command_channel_id_preset:
                c = client.get_channel(int(client.command_channel_id_preset))
                if c and (main is None or same_guild(c, main)):
                    client.command_channel = c
                    return c
        except Exception: pass
        return main

    def manual_busy_reason():
        return client.manual_watch.busy_reason()

    fast_setup_deferred = False

    async def run_fast_setup():
        nonlocal fast_setup_deferred
        if not client.fast_setup:
            fast_setup_deferred = False
            return False
        user_id = getattr(client.user, "id", None)

        def setup_allowed():
            nonlocal fast_setup_deferred
            if not (
                user_id is not None and getattr(client.user, "id", None) == user_id
                and client.fast_setup and not client.is_paused
                and not is_maintenance_active() and not key_limit_blocks(client, AREA_OTHER)
            ):
                return False
            fast_setup_deferred = manual_busy_reason() is not None
            return not fast_setup_deferred

        if not setup_allowed():
            return False
        channel = _get_command_channel()
        if channel is None:
            return False
        runner = getattr(client, "fast_setup_runner", None)
        if runner is None or runner.key != str(user_id):
            runner = client.fast_setup_runner = FastSetup(_get_account_state_store(), str(user_id))
        return await runner.run(
            client.fast_setup, client.fast_setup_round,
            lambda channel, message: guarded_send(channel, message, is_allowed=setup_allowed),
            channel, prefix=client.mudae_prefix, message=client.fast_setup_message,
            log=lambda message, level: BotLogger.log(message, preset_name, level),
        )

    def log_fast_setup_error(error):
        message = str(error).encode("ascii", "backslashreplace").decode("ascii")
        BotLogger.log(f"Fast setup error: {message}", preset_name, "ERROR")

    async def run_live_fast_setup():
        try:
            await run_fast_setup()
        except Exception as error:
            log_fast_setup_error(error)

    def same_guild(a, b):
        return a is not None and b is not None and getattr(getattr(a, "guild", None), "id", None) == getattr(getattr(b, "guild", None), "id", None)

    async def _resolve_administrative_command_channel(fallback_channel=None):
        """Resolve a configured command channel, fetching it if this client missed its cache entry."""
        main = fallback_channel or getattr(client, "_main_channel", None)
        configured_id = str(getattr(client, "command_channel_id_preset", "") or "").strip()
        cached = getattr(client, "command_channel", None)

        if not configured_id:
            return cached if cached is not None and (main is None or same_guild(cached, main)) else main

        if cached is not None and (main is None or same_guild(cached, main)):
            return cached

        candidate = None
        try:
            channel_id = int(configured_id)
            candidate = client.get_channel(channel_id)
            if candidate is None:
                fetch_channel = getattr(client, "fetch_channel", None)
                if callable(fetch_channel):
                    candidate = await fetch_channel(channel_id)
            if candidate is not None and (main is None or same_guild(candidate, main)):
                client.command_channel = candidate
                return candidate
        except Exception:
            candidate = None

        if not getattr(client, "_command_channel_fallback_logged", False):
            client._command_channel_fallback_logged = True
            BotLogger.log(
                "Configured command channel is unavailable; administrative command is using the normal fallback channel.",
                preset_name,
                "DEBUG",
                client,
            )
        return main

    def _get_forcedivorce_channel(fallback_channel=None):
        configured = getattr(client, "forcedivorce_channel", None)
        if configured is not None:
            return configured
        try:
            if client.forcedivorce_channel_id_preset:
                configured = client.get_channel(int(client.forcedivorce_channel_id_preset))
                if configured is not None:
                    return configured
        except Exception:
            pass
        return fallback_channel or getattr(client, "_main_channel", None)

    async def main_status_loop(client, channel):
        BotLogger.log("Main status loop started.", preset_name, "INFO")
        while not client.is_closed():
            try:
                if client.is_paused:
                    await pause_interruptible_sleep(client, 1)
                    continue
                if is_maintenance_active():
                    await asyncio.sleep(15)  # Quietly sleep during maintenance
                    continue
                await check_status(client, channel, client.mudae_prefix, scheduler_cycle_id=None)
                await asyncio.sleep(1.5)
            except asyncio.CancelledError: break
            except Exception as e:
                BotLogger.log(f"Main loop error: {e}. Retrying in 60s.", preset_name, "ERROR")
                await asyncio.sleep(60)

    def recover_after_reconnect():
        """Bring the loops back after Discord reconnects or resumes the session."""
        if client.loot_automation is not None:
            task = client._main_loop_task
            if task is None or task.done():
                client._main_loop_task = client.loop.create_task(client.loot_automation.run(client._main_channel))
            return
        clear_pending_mk_roll(reason="discord-reconnect")
        release_roll_count_reconciliation(client)
        BotLogger.log(f"Reconnected: {client.user}. Checking health...", preset_name, "INFO")
        # A resume may happen while the old loop is waiting for a reset.
        # Do not let that pre-disconnect monotonic suppression postpone the
        # reconciliation that makes reset-bound state authoritative again.
        client._status_cycle_not_before_monotonic = 0.0
        anchors_valid = bool(
            getattr(client.roll_reset_anchor, "confidence", False)
            and getattr(client.claim_reset_anchor, "confidence", False)
        )
        if not anchors_valid or status_dirty_fields(client):
            request_status_refresh(reason="discord-reconnect", urgent=True)
        else:
            BotLogger.log("Gateway resume retained trustworthy reset anchors; no status sync needed.", preset_name, "DEBUG", client)
        task = client._main_loop_task
        if task is None or task.done():
            c = getattr(client, '_main_channel', None)
            if c:
                client._main_loop_task = client.loop.create_task(main_status_loop(client, c) if client.rolling_enabled else snipe_only_status_loop(client, c))
        else:
            if client._immediate_check_event: client._immediate_check_event.set()

    @client.event
    async def on_resumed():
        # discord.py fires on_resumed, not on_ready, when it resumes the old
        # session. on_disconnect already dropped the pending roll state, so the
        # loops need the same recovery as after a full reconnect.
        if client._has_initialized:
            recover_after_reconnect()

    @client.event
    async def on_ready():
        client._mobile_owned_loop = asyncio.get_running_loop()
        ws = getattr(client, "ws", None)
        if ws and getattr(ws, "session_id", None): client.mudae_session_id = ws.session_id

        if client._has_initialized:
            recover_after_reconnect()
            return

        client._has_initialized = True
        client.is_processing_cycle = False
        client._immediate_check_event = asyncio.Event()
        client._runtime_state_event = asyncio.Event()
        client._claim_evidence_event = asyncio.Event()
        runtime_mode = "Android" if IS_TERMUX else ("EXE" if getattr(sys, "frozen", False) else "Python")
        BotLogger.log(f"MudaRemote v{CURRENT_VERSION} | {runtime_mode}", preset_name, "INFO")
        BotLogger.log(f"Ready: {client.user}", preset_name, "INFO")
        try:
            _account_names.record_login(_get_account_state_store(), str(getattr(client.user, "id", "")), token, client.user)
        except Exception:
            pass
        client.loop.create_task(health_monitor_task())

        try: target_ch_id = int(target_channel_id)
        except Exception:
            BotLogger.log(f"Err: Invalid channel ID format: {target_channel_id}", preset_name, "ERROR"); await client.close(); return

        channel = client.get_channel(target_ch_id) or await client.fetch_channel(target_ch_id)
        if not channel or not isinstance(channel, (discord.TextChannel, discord.Thread, discord.VoiceChannel)):
            BotLogger.log(f"Err: Target channel {target_ch_id} not available or not text-like", preset_name, "ERROR"); await client.close(); return

        client._main_channel = channel

        # Command channel resolution
        if client.command_channel_id_preset:
            try:
                cmd_ch = client.get_channel(int(client.command_channel_id_preset)) or await client.fetch_channel(int(client.command_channel_id_preset))
                if cmd_ch and isinstance(cmd_ch, (discord.TextChannel, discord.Thread, discord.VoiceChannel)):
                    client.command_channel = cmd_ch
                    BotLogger.log(f"Command channel set: #{cmd_ch.name} ({cmd_ch.id})", preset_name, "INFO")
            except Exception:
                BotLogger.log("Command channel config failed. Falling back to main channel.", preset_name, "WARN")

        if client.forcedivorce_channel_id_preset:
            try:
                forcedivorce_ch = (
                    client.get_channel(int(client.forcedivorce_channel_id_preset))
                    or await client.fetch_channel(int(client.forcedivorce_channel_id_preset))
                )
                if forcedivorce_ch and isinstance(forcedivorce_ch, (discord.TextChannel, discord.Thread, discord.VoiceChannel)):
                    client.forcedivorce_channel = forcedivorce_ch
                    BotLogger.log(
                        f"Forcedivorce channel set: #{forcedivorce_ch.name} ({forcedivorce_ch.id})",
                        preset_name,
                        "INFO",
                    )
                else:
                    BotLogger.log("Forcedivorce channel is not text-like. Falling back to roll channel.", preset_name, "WARN")
            except Exception:
                BotLogger.log("Forcedivorce channel config failed. Falling back to roll channel.", preset_name, "WARN")

        if client.rolling_enabled or client.loot_automation is not None:
            if not channel.permissions_for(channel.guild.me).send_messages:
                BotLogger.log("No Send Permissions in roll channel", preset_name, "ERROR"); await client.close(); return

        manual_start_delay = max(0.0, float(start_delay))
        automated_startup_stagger = max(
            0.0,
            float(getattr(client, "persistent_stagger_seconds", 0)),
        )
        total_start_delay = manual_start_delay + automated_startup_stagger
        BotLogger.log(
            f"Starting in {total_start_delay:.1f}s "
            f"(manual: {manual_start_delay:.1f}s, automated stagger: {automated_startup_stagger:.1f}s)...",
            preset_name,
            "INFO",
        )
        await pause_interruptible_sleep(client, total_start_delay + random.uniform(0.1, 0.5))

        if is_inactive_hour():
            wait_s = seconds_until_active()
            BotLogger.log(f"Inactive hours active. Sleeping {wait_s/60:.0f}m.", preset_name, "RESET")
            await pause_interruptible_sleep(client, wait_s)

        if client.loot_automation is not None:
            BotLogger.log(f"Kakera Loot mode: {preset_data['loot_mode']}. Normal rolling and sniping are disabled for this profile.", preset_name, "INFO")
            client._main_loop_task = client.loop.create_task(client.loot_automation.run(channel))
            client._live_preset_ready = True

            # Notify runtime instance that client is ready
            runtime_callback = preset_data.get("_runtime_ready_callback")
            if callable(runtime_callback):
                try:
                    runtime_callback(client)
                except Exception as e:
                    BotLogger.log(f"Runtime ready callback error: {e}", preset_name, "WARN")
            return

        try:
            await run_fast_setup()
        except Exception as error:
            log_fast_setup_error(error)

        user_id = getattr(client.user, "id", None)
        if user_id is not None:
            client.perk_upgrader = PerkUpgrader(
                key=str(user_id), store=_get_account_state_store(),
                send=guarded_send, click=guarded_click, wait=active_delay,
                log=log_perk10,
            )
            client.loop.create_task(perk10_schedule_task())
            client.kakera_giver, client.sphere_giver = (
                MainAccountGiver(kind, key=str(user_id), store=_get_account_state_store(),
                                 send=guarded_send, wait=active_delay, log=log_give)
                for kind in (TOTAL_KAKERA, TOTAL_SPHERES)
            )
            client.harem_giver = HaremGiver(
                key=str(user_id), store=_get_account_state_store(),
                send=guarded_send, click=guarded_click, wait=active_delay, log=log_give,
            )
            client._gift_partner = MainPartner(
                user_id=user_id, name=getattr(client.user, "name", ""), loop=client.loop,
                answer=answer_as_main, busy_reason=lambda: give_busy_reason(receiving_ok=True),
            )
            client.loop.create_task(give_schedule_task())

        if client.rolling_enabled:
            if not client.skip_initial_commands:
                cmd_ch = _get_command_channel() or channel
                try:
                    if not await guarded_send(cmd_ch, f"{client.mudae_prefix}limroul 1 1 1 1"):
                        return
                    if not await active_delay(1.0 + random.uniform(0.1, 0.4)):
                        return
                except Exception as e:
                    BotLogger.log(f"Setup error: {e}", preset_name, "ERROR"); await client.close(); return
            client._main_loop_task = client.loop.create_task(main_status_loop(client, channel))
            if client.scheduled_roll_times and client._scheduled_roll_task is None:
                client._scheduled_roll_task = client.loop.create_task(scheduled_roll_task(channel))
        else:
            client._main_loop_task = client.loop.create_task(snipe_only_status_loop(client, channel))
        client._live_preset_ready = True

        # Notify runtime instance that client is ready
        runtime_callback = preset_data.get("_runtime_ready_callback")
        if callable(runtime_callback):
            try:
                runtime_callback(client)
            except Exception as e:
                BotLogger.log(f"Runtime ready callback error: {e}", preset_name, "WARN")

    @client.event
    async def on_disconnect():
        clear_pending_mk_roll(reason="discord-disconnect")
        release_roll_count_reconciliation(client)

    async def health_monitor_task():
        unhealthy = 0
        checks = 0
        while not client.is_closed():
            for _ in range(30):
                await asyncio.sleep(2)
                if client.is_closed():
                    return
                await client._preset_reload.poll_once()
                if fast_setup_deferred and manual_busy_reason() is None:
                    await run_live_fast_setup()
            request_hourly_status_refresh()
            checks += 1
            # One minute per check: give freed memory back to the OS every hour.
            if checks % 60 == 5:
                try:
                    release_free_memory()
                except Exception:
                    pass
            # Report memory 10 minutes after start, then hourly.
            if getattr(client, "debug_mode", False) and checks % 60 == 10:
                try:
                    BotLogger.log(memory_report(client), preset_name, "DEBUG", client)
                except Exception as e:
                    BotLogger.log(f"Memory report failed: {e}", preset_name, "DEBUG", client)
            if client.latency == float('inf'):
                unhealthy += 1
                BotLogger.log(f"Connection lost ({unhealthy}/3).", preset_name, "ERROR")
            else:
                if unhealthy > 0: BotLogger.log(f"Reconnected. Ping: {client.latency * 1000:.0f}ms.", preset_name, "INFO")
                unhealthy = 0
            if unhealthy >= 3:
                BotLogger.log("Connection dead. Restarting.", preset_name, "ERROR")
                try: await client.close()
                except Exception: pass
                return

    async def handle_dk_power_management(client, channel, tu_content):
        c_low = tu_content.lower()
        stock_match = re.search(REGEX_PATTERNS["DK_STOCK"], c_low)
        if stock_match: client.dk_stock_count = int(stock_match.group(1))
        elif re.search(REGEX_PATTERNS["DK_READY"], c_low): client.dk_stock_count = 1
        else: client.dk_stock_count = 0

        if client.dk_stock_count == 0: return

        try:
            power_match = re.search(REGEX_PATTERNS["DK_POWER"], c_low)
            consumption_match = re.search(REGEX_PATTERNS["DK_CONSUMPTION"], c_low)
            if not power_match or not consumption_match: return

            cost = int(consumption_match.group(1))
            if client.kakera_filter_match_mode == 'all':
                cost = calculate_kakera_power_cost(cost, has_chaos_discount=client.only_chaos,
                                                  has_perk_eight_discount=client.perk_eight_only)
            elif (client.only_chaos or client.perk_eight_only) and not any((
                client.shop_perk_7_only, client.mk_only, client.op_perk_5_only, client.wish_starwish_kakera_only,
            )):
                cost = calculate_kakera_power_cost(cost, has_perk_eight_discount=True)

            rolls_left = None
            reset_minutes = None
            rolls_match = re.search(REGEX_PATTERNS["ROLLS_COUNT"], c_low, re.DOTALL)
            if rolls_match:
                try:
                    rolls_left = int(re.sub(r"[^\d]", "", rolls_match.group(1)))
                except ValueError:
                    pass
                reset_minutes = parse_timer_minutes("ROLL_RESET_TU", c_low[rolls_match.end():])
            if reset_minutes is None:
                reset_minutes = parse_timer_minutes("ROLL_RESET", c_low)
            power = int(power_match.group(1))
            trigger = client.auto_dk_min_power or cost
            if (rolls_left == 0 and reset_minutes is not None
                    and min(client.max_dk_power, power + reset_minutes / 3) >= trigger):
                BotLogger.log(
                    f"DK: Skipping $dk, no rolls left and power regenerates to {trigger}% before the roll reset.",
                    preset_name, "DEBUG", client,
                )
                return

            async with get_kakera_action_lock():
                await refill_dk_if_needed(channel, cost)
        except Exception as e:
            BotLogger.log(f"DK logic error: {e}", preset_name, "ERROR")

    async def snipe_only_status_loop(client, channel):
        BotLogger.log("Snipe-only: Performing initial handshake...", preset_name, "INFO")
        handshake = False
        while not client.is_closed():
            if client.is_paused:
                await pause_interruptible_sleep(client, 1)
                continue
            if is_maintenance_active():
                await asyncio.sleep(15)
                continue
            try:
                await check_status(client, channel, client.mudae_prefix, proceed_to_rolls=False)
                if client.claim_right_available or client.next_claim_reset_at_utc:
                    BotLogger.log(
                        "Snipe-only: authoritative startup state reconciled.",
                        preset_name,
                        "DEBUG",
                        client,
                    )
                    handshake = True
                    break
                await _interruptible_sleep(30)
            except Exception:
                await _interruptible_sleep(30)
        if not handshake: return
        BotLogger.log("Snipe-only: Handshake complete. Entering Ghost Mode.", preset_name, "INFO")
        while not client.is_closed():
            if client.is_paused:
                await pause_interruptible_sleep(client, 1)
                continue
            if client.desync_detected:
                await check_status(client, channel, client.mudae_prefix, proceed_to_rolls=False)
                await active_delay(1)
                continue
            now = datetime.datetime.now(datetime.timezone.utc)
            reset_at = client.next_claim_reset_at_utc
            cached_reset = getattr(client, "_snipe_claim_refresh_reset_at_utc", None)
            if reset_at and cached_reset != reset_at:
                client._snipe_claim_refresh_reset_at_utc = reset_at
                client._snipe_claim_refresh_at_utc = reset_at
                client._snipe_claim_refresh_completed_for = None

            refresh_at = getattr(client, "_snipe_claim_refresh_at_utc", None)
            refresh_completed_for = getattr(client, "_snipe_claim_refresh_completed_for", None)
            if reset_at and refresh_at and refresh_completed_for != reset_at:
                if refresh_at > now:
                    wait_s = max(1.0, (refresh_at - now).total_seconds())
                    BotLogger.log(f"Snipe-only: Silent. Sleeping {wait_s/60:.1f}m.", preset_name, "RESET")
                    try: await _interruptible_sleep(wait_s)
                    except asyncio.CancelledError: break
                    continue

                client._snipe_claim_refresh_completed_for = reset_at
                client._claim_reset_refresh_requested = True
                request_status_refresh({"claim"}, reason="snipe-claim-reset", urgent=True)
                await check_status(client, channel, client.mudae_prefix, proceed_to_rolls=False)
                continue

            await _interruptible_sleep(10)

    async def _interruptible_sleep(seconds):
        if getattr(client, "_runtime_stopping", False):
            return
        evt = client._immediate_check_event
        if evt is None:
            await pause_interruptible_sleep(client, seconds)
            return
        try:
            await asyncio.wait_for(evt.wait(), timeout=max(0.0, seconds))
            evt.clear()
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            pass

    def schedule_daily_rolls_claim_wake(deadline):
        if deadline is None:
            return
        existing = getattr(client, '_daily_rolls_claim_wake_handle', None)
        if getattr(client, '_daily_rolls_claim_wake_at_utc', None) == deadline and existing is not None and not existing.cancelled():
            return
        if existing is not None and not existing.cancelled():
            existing.cancel()

        owner_at_schedule = client.normal_roll_action_owner
        expected_roll_cycle_id = (
            owner_at_schedule.cycle_id if owner_at_schedule.is_waiting_claim() else None
        )

        def wake_at_claim_reset():
            if getattr(client, '_daily_rolls_claim_wake_at_utc', None) != deadline:
                return
            if (
                expected_roll_cycle_id is not None
                and client.normal_roll_action_owner.cycle_id != expected_roll_cycle_id
            ):
                return
            client._daily_rolls_claim_wake_handle = None
            client._daily_rolls_claim_wake_at_utc = None
            # The claim anchor is account-private and authoritative.  A
            # claim-hour wake therefore advances it locally; `/tu` remains a
            # recovery command for dirty or contradictory state.
            advance_predicted_reset_cycles(datetime.datetime.now(timezone.utc))
            # The pending normal-action owner evaluates Auto $rolls at its
            # already chosen visible deadline; this wake does not start a
            # status cycle or a second roll scheduler.
            owner = client.normal_roll_action_owner
            if owner.is_waiting_claim() and client.claim_right_available:
                now_utc = datetime.datetime.now(timezone.utc)
                state = get_normal_roll_cycle_state(client, owner.cycle_id)
                normal_roll_count = max(0, int(state.remaining if state and state.remaining is not None else client._normal_roll_action_roll_counts.get(owner.cycle_id, 0)))
                latest_action, fits_before_reset = normal_roll_start_window(
                    now_utc, client.roll_reset_at_utc, normal_roll_count,
                    client.roll_speed, client.use_slash_rolls,
                    pre_roll_seconds=NORMAL_ROLL_PREROLL_RESERVE_SECONDS,
                )
                has_usable_window = normal_roll_has_usable_window(
                    now_utc,
                    client.roll_reset_at_utc,
                    client.roll_speed,
                    client.use_slash_rolls,
                    pre_roll_seconds=NORMAL_ROLL_PREROLL_RESERVE_SECONDS,
                )
                if not fits_before_reset and not has_usable_window:
                    # The claim wait has ended; restore the owner to its
                    # eligible pending state before atomically sealing the
                    # exhausted execution window.
                    if owner.resume_claim(owner.cycle_id):
                        defer_owned_normal_roll_window(owner.cycle_id)
                    BotLogger.log(
                        "Timing Variation: no safe batch window remains; deferring normal rolls to the next cycle.",
                        preset_name, "WARN", client,
                    )
                    return
                owner.resume_after_claim(
                    cycle_id=owner.cycle_id,
                    now_utc=now_utc,
                    latest_action_at_utc=latest_action,
                )
                if not fits_before_reset and has_usable_window:
                    if owner.mark_boundary_aware(owner.cycle_id):
                        BotLogger.log(
                            "Timing Variation: batch crosses the next reset; starting with reset-aware handoff.",
                            preset_name,
                            "DEBUG",
                            client,
                        )
                schedule_owned_normal_roll_action(owner.cycle_id, now_utc)

        seconds = max(0.05, (deadline - datetime.datetime.now(datetime.timezone.utc)).total_seconds())
        client._daily_rolls_claim_wake_at_utc = deadline
        client._daily_rolls_claim_wake_handle = client.loop.call_later(seconds, wake_at_claim_reset)
        BotLogger.log(
            f"Auto $rolls: waiting for claim reset in {max(0, round(seconds / 60))}m.",
            preset_name,
            "DEBUG",
            client,
        )

    def evaluate_daily_rolls(now_utc=None):
        """Return the one canonical Auto $rolls decision for scheduling and execution."""
        now_utc = now_utc or datetime.datetime.now(datetime.timezone.utc)
        current_cycle = getattr(client, "current_roll_cycle_id", None)
        if current_cycle is None and getattr(client, "roll_reset_anchor", None) is not None:
            current_cycle = client.roll_reset_anchor.cycle_id_for_boundary(
                client.roll_reset_anchor.next_boundary_index - 1,
            )
            client.current_roll_cycle_id = current_cycle
        # beta.14 used a rounded future reset timestamp as a temporary usage
        # marker.  That can overlap the first seconds of the next real cycle.
        # A successful command is instead owned by the stable local cycle.
        if current_cycle is not None:
            client.rolls_used_this_interval_utc = None
        elif not rolls_usage_is_active(client.rolls_used_this_interval_utc, now_utc):
            client.rolls_used_this_interval_utc = None
        limit_reset_at = getattr(client, '_rolls_item_limit_reset_at_utc', None)
        if current_cycle is not None and getattr(client, "_rolls_item_limit_cycle_id", None) != current_cycle:
            client.rolls_item_used_count = 0
            client._rolls_item_limit_reset_at_utc = None
            client._rolls_item_limit_cycle_id = current_cycle
        elif current_cycle is None and limit_reset_at is not None and now_utc >= limit_reset_at:
            client.rolls_item_used_count = 0
            client._rolls_item_limit_reset_at_utc = None
        claim_hour_until = client._daily_rolls_claim_hour_until_utc
        observed_reset = client._daily_rolls_observed_claim_reset_utc
        claim_reset = client.next_claim_reset_at_utc
        claim_hour_active = bool(
            claim_hour_until and observed_reset and now_utc < claim_hour_until
            and (now_utc >= observed_reset or claim_reset == observed_reset)
        )
        if not claim_hour_active:
            client._daily_rolls_claim_hour_until_utc = None
            client._daily_rolls_observed_claim_reset_utc = None
        # Preserve an observed reset inside this roll interval, not a verdict
        # derived from a cached threshold round or from the latch itself.
        if (
            client.auto_rolls_only_claim_hour and claim_reset
            and client.roll_reset_at_utc
            and now_utc < claim_reset <= client.roll_reset_at_utc
        ):
            client._daily_rolls_claim_hour_until_utc = client.roll_reset_at_utc
            client._daily_rolls_observed_claim_reset_utc = claim_reset
        decision = daily_rolls_decision(
            enabled=client.auto_rolls_enabled,
            only_claim_hour=client.auto_rolls_only_claim_hour,
            # "Main keeps rolling while an alt can claim": an alt's claim/$rt counts here.
            claim_right_available=bool(client.claim_right_available or alt_claim_counts()),
            key_mode=client.key_mode,
            auto_rolls_in_key_mode=client.auto_rolls_in_key_mode,
            next_claim_reset_at_utc=client.next_claim_reset_at_utc,
            roll_reset_at_utc=client.roll_reset_at_utc,
            used_this_interval=(
                client.rolls_used_cycle_id == current_cycle
                if current_cycle is not None
                else client.rolls_used_this_interval_utc is not None
            ),
            limit_reached=bool(client.auto_rolls_limit and client.rolls_item_used_count >= client.auto_rolls_limit),
            ack_retry_ready=time.monotonic() >= client._rolls_ack_retry_after,
            claim_hour_active=claim_hour_active,
            now_utc=now_utc,
            claim_interval=getattr(client, "claim_interval", 180),
        )
        deadline = next_daily_rolls_wake_deadline(decision, client.next_claim_reset_at_utc)
        if deadline is not None:
            schedule_daily_rolls_claim_wake(deadline)
        return decision

    def _schedule_owned_normal_action_callback(
        logical_roll_cycle_id,
        delay=0.0,
        *,
        replace_existing=False,
    ):
        existing = getattr(client, "_predicted_roll_action_handle", None)
        if existing is not None and not existing.cancelled():
            if (
                not replace_existing
                and getattr(client, "_predicted_roll_action_cycle_id", None) == logical_roll_cycle_id
            ):
                return
            existing.cancel()
        client._predicted_roll_action_cycle_id = logical_roll_cycle_id

        def run_owned_normal_action():
            if getattr(client, "_predicted_roll_action_cycle_id", None) != logical_roll_cycle_id:
                return
            client._predicted_roll_action_handle = None
            client._predicted_roll_action_cycle_id = None
            task = client.loop.create_task(execute_owned_normal_roll_action(logical_roll_cycle_id))
            if task is not None:
                task.add_done_callback(recover_failed_normal_action)

        def recover_failed_normal_action(task):
            if task.cancelled() or task.exception() is None or _mobile_runtime_stop_event.is_set():
                return
            BotLogger.log(f"Roll action failed; refreshing status before retry: {task.exception()}", preset_name, "ERROR")
            owner = client.normal_roll_action_owner
            if owner.cycle_id == logical_roll_cycle_id:
                owner.defer(logical_roll_cycle_id)
                owner.resume_claim(logical_roll_cycle_id)
                client._normal_roll_transaction_cycle_id = None
                client.is_actively_rolling = False
                client._auto_rolls_ack_ambiguous_cycle_id = None
                client._auto_rolls_reconcile_cycle_id = None
                request_status_refresh({"claim", "rolls"}, reason="normal-action-failed", urgent=True)
                _schedule_owned_normal_action_callback(logical_roll_cycle_id, 10.0)

        client._predicted_roll_action_handle = client.loop.call_later(
            max(0.0, delay),
            run_owned_normal_action,
        )

    def request_roll_count_reconciliation(logical_roll_cycle_id):
        """Request one authoritative count refresh for one uncertain cycle."""
        if not claim_roll_count_reconciliation(client, logical_roll_cycle_id):
            return False
        request_status_refresh(
            {"rolls"},
            reason="normal-action-count-reconcile",
            urgent=True,
        )
        return True

    def wake_existing_owned_normal_action(logical_roll_cycle_id):
        """Wake a clean pending owner without creating it or redrawing timing."""
        return rearm_existing_normal_roll_action(
            client,
            logical_roll_cycle_id,
            _schedule_owned_normal_action_callback,
        )

    def defer_owned_normal_roll_window(logical_roll_cycle_id):
        """Seal one exhausted cycle and sleep until its trusted successor boundary."""
        return defer_normal_roll_window(
            client,
            logical_roll_cycle_id,
            getattr(client, "roll_reset_at_utc", None),
        )

    def request_private_roll_count_sync_now(logical_roll_cycle_id):
        """Promote one unknown successor sync from a timer to an immediate status demand."""
        if logical_roll_cycle_id is None or not getattr(client, "rolling_enabled", True):
            return False
        if logical_roll_cycle_id != getattr(client, "current_roll_cycle_id", None):
            return False
        state = get_normal_roll_cycle_state(client, logical_roll_cycle_id)
        if state is not None and state.remaining is not None and not state.count_uncertain:
            return False
        if getattr(client, "_roll_count_sync_requested_cycle_id", None) == logical_roll_cycle_id:
            return False
        handle = getattr(client, "_roll_count_sync_handle", None)
        if handle is not None and not handle.cancelled():
            handle.cancel()
        client._roll_count_sync_handle = None
        client._roll_count_sync_at_utc = None
        client._roll_count_sync_cycle_id = logical_roll_cycle_id
        client._roll_count_sync_requested_cycle_id = logical_roll_cycle_id
        request_status_refresh(
            {"rolls"},
            reason="private-roll-count-sync",
            urgent=True,
        )
        return True

    async def complete_owned_normal_roll_transaction(logical_roll_cycle_id, channel):
        """Release the old owner and hand its lane to one cycle-aware successor."""
        owner = client.normal_roll_action_owner
        if owner.cycle_id != logical_roll_cycle_id or owner.state != "executing":
            return False
        owner.complete(logical_roll_cycle_id)
        extra_rolls = max(0, int(getattr(client, "_local_extra_rolls_pending", 0) or 0))
        if owner.state == "pending":
            queued_cycle = owner.cycle_id
            client.current_roll_cycle_id = queued_cycle
            queued_state = get_normal_roll_cycle_state(client, queued_cycle)
            is_uncertain = bool(
                (getattr(client, "cross_cycle_roll_count_uncertain", False)
                 and getattr(client, "cross_cycle_uncertain_cycle_id", None) == queued_cycle)
                or (queued_state is not None and (
                    queued_state.count_uncertain or queued_state.remaining is None
                ))
            )
            if is_uncertain:
                client.predicted_roll_state_valid = False
                client.rolls_left = extra_rolls
                if roll_cycle_uncertainty_requires_status(queued_state):
                    mark_status_dirty(client, {"rolls"}, reason="cross-cycle-roll-uncertainty")
            else:
                remaining = (
                    queued_state.remaining
                    if queued_state and queued_state.remaining is not None
                    else client._normal_roll_action_roll_counts.get(queued_cycle, 0)
                )
                client.rolls_left = max(0, int(remaining or 0)) + extra_rolls
                client.predicted_roll_state_valid = True
                client.predicted_roll_cycle_id = queued_cycle
                schedule_owned_normal_roll_action(
                    queued_cycle, datetime.datetime.now(timezone.utc)
                )
        elif (
            getattr(client, "current_roll_cycle_id", None) is not None
            and client.current_roll_cycle_id != logical_roll_cycle_id
            and owner.cycle_id == logical_roll_cycle_id
        ):
            # No trusted successor was queued while the old transaction was
            # executing (normally because its private count is unknown). Do
            # not leave the completed owner or its unsent old-cycle count
            # live; rebase the lane and request exactly one successor sync.
            successor_cycle_id = client.current_roll_cycle_id
            owner.rebase_completed(logical_roll_cycle_id, successor_cycle_id)
            successor_state = get_normal_roll_cycle_state(client, successor_cycle_id)
            successor_is_clean = bool(
                successor_state is not None
                and successor_state.remaining is not None
                and not successor_state.count_uncertain
            )
            if successor_is_clean:
                client.rolls_left = max(0, int(successor_state.remaining)) + extra_rolls
                client.predicted_roll_state_valid = True
                client.predicted_roll_cycle_id = successor_cycle_id
            else:
                # Only separately tracked Kakera extras survive this handoff;
                # unsent normal rolls belong to the expired old cycle.
                client.rolls_left = extra_rolls
                client.predicted_roll_state_valid = False
                request_private_roll_count_sync_now(successor_cycle_id)
            schedule_owned_normal_roll_action(
                successor_cycle_id,
                datetime.datetime.now(timezone.utc),
            )
        elif getattr(client, "current_roll_cycle_id", None) == logical_roll_cycle_id:
            old_state = get_normal_roll_cycle_state(client, logical_roll_cycle_id)
            old_remaining = (
                old_state.remaining
                if old_state is not None and old_state.remaining is not None
                else 0
            )
            client.rolls_left = max(0, int(old_remaining or 0)) + extra_rolls
        _prune_normal_action_metadata()
        if getattr(client, "_deferred_independent_known_work", False):
            client._deferred_independent_known_work = False
            # A batch that outlasts the roll reset ends with a successor already
            # queued, so this gap may be the only one until rolls run out.
            client._independent_work_between_batches = True
            try:
                await run_independent_known_work(channel, client.current_roll_cycle_id)
            finally:
                client._independent_work_between_batches = False
        return True

    async def refresh_status_before_rolls(channel, logical_roll_cycle_id):
        """Refresh private cooldowns before a predicted batch can send commands."""
        if getattr(client, "is_processing_cycle", False) or client._pre_roll_status_required:
            return False
        checked_at = getattr(client, "_pre_roll_status_requested_at", None)
        now_utc = datetime.datetime.now(timezone.utc)
        if (
            client.last_tu_snapshot_complete
            and client._pre_roll_status_cycle_id == logical_roll_cycle_id
            and checked_at is not None
            and checked_at.date() == now_utc.date()
            and (now_utc - checked_at).total_seconds() < 60
            and not (status_dirty_fields(client) & {"claim", "rolls", "rt"})
        ):
            return True
        if client.last_tu_snapshot_complete and client._pre_roll_status_cycle_id == logical_roll_cycle_id:
            # This cycle already paid its query delay. Refreshing after slow
            # prerequisites or channel activity must not draw another wait.
            client._tu_timing_deadline_utc = now_utc
        client._pre_roll_status_cycle_id = None
        client._pre_roll_status_required = True
        mark_status_dirty(client, {"claim", "rolls", "dk", "points"}, reason="pre-roll-status")
        try:
            await check_status(client, channel, client.mudae_prefix, proceed_to_rolls=False)
            return bool(
                client.last_tu_snapshot_complete
                and client._pre_roll_status_cycle_id == logical_roll_cycle_id
                and client.current_roll_cycle_id == logical_roll_cycle_id
                and not (status_dirty_fields(client) & {"claim", "rolls", "rt"})
            )
        finally:
            client._pre_roll_status_required = False

    def planned_saved_rolls():
        """Saved rolls Auto $us can still pull during this hour's dump."""
        if (not client.auto_us_enabled or client.us_failed_this_cycle
                or (client.auto_us_stop_on_claim and not client.claim_right_available
                    and not alt_claim_counts())):
            return 0
        if client.auto_us_limit > 0:
            return max(0, client.auto_us_limit - client.us_pulled_this_cycle)
        return 20

    def panic_lead_minutes():
        """Configured panic minutes, widened until the whole dump still fits."""
        return lurker_panic_lead_minutes(
            client.panic_roll_minutes, (client.rolls_left or 0) + planned_saved_rolls(),
            client.roll_speed, client.use_slash_rolls,
        )

    def lurker_panic_window_open(now_utc):
        """Whether a status check now belongs to the Lurker panic dump."""
        reset_at = getattr(client, "next_claim_reset_at_utc", None)
        if reset_at is None:
            return False
        seconds_left = max(0.0, (reset_at - now_utc).total_seconds())
        # $tu reports whole minutes, so the panic wake can land a minute early.
        is_panic_window, _ = lurker_window_state(
            lurker_mode=client.lurker_mode,
            final_round_only=getattr(client, "lurker_final_round_only", False),
            claim_available=client.claim_right_available,
            claim_reset_minutes=int(max(0.0, seconds_left - 60.0) // 60),
            panic_roll_minutes=panic_lead_minutes(),
            round_minutes=client.roll_interval,
        )
        return is_panic_window

    def owned_roll_lurker_hold_seconds():
        """Seconds a scheduled batch must wait for the Lurker panic window.

        The batch may have been scheduled in an earlier round, so the window
        is read again from the claim reset when the batch wakes.
        """
        reset_at = getattr(client, "next_claim_reset_at_utc", None)
        if reset_at is None:
            return 0.0
        seconds_left = max(0.0, (reset_at - datetime.datetime.now(timezone.utc)).total_seconds())
        # Whole minutes, as $tu shows them: a reset anchor a few seconds past
        # the round boundary still belongs to the last round.
        claim_reset_minutes = int(seconds_left // 60)
        is_panic_window, is_lurking = lurker_window_state(
            lurker_mode=client.lurker_mode,
            final_round_only=getattr(client, "lurker_final_round_only", False),
            claim_available=client.claim_right_available,
            claim_reset_minutes=claim_reset_minutes,
            panic_roll_minutes=panic_lead_minutes(),
            round_minutes=client.roll_interval,
        )
        if is_panic_window:
            client.current_min_kakera_for_roll_claim = 0
            return 0.0
        if not is_lurking:
            return 0.0
        hold_seconds = seconds_left - panic_lead_minutes() * 60.0
        BotLogger.log(f"Lurking Mode: Holding the rolls. Panic in {int(hold_seconds // 60)}m.", preset_name, "INFO")
        return max(1.0, hold_seconds)

    async def play_sphere_boards_before_batch(channel, logical_roll_cycle_id):
        """Give deferred boards one turn per cycle ahead of its normal batch."""
        if (not getattr(client, "_deferred_independent_known_work", False)
                or client.lurker_mode
                or client.time_rolls_to_claim_reset
                or client._sphere_boards_before_batch_cycle_id == logical_roll_cycle_id
                or not any_sphere_game_enabled(client)):
            return False
        client._sphere_boards_before_batch_cycle_id = logical_roll_cycle_id
        client._independent_work_between_batches = True
        try:
            await client.sphere_runtime.run_available_sphere_games(channel)
        except Exception as e:
            BotLogger.log(f"Sphere boards failed before rolls: {e}", preset_name, "ERROR")
            retry_at = time.monotonic() + 300.0
            for kind in SPHERE_GAME_KINDS:
                client._sphere_game_retry_after[kind] = retry_at
        finally:
            client._independent_work_between_batches = False
        return True

    async def execute_owned_normal_roll_action(logical_roll_cycle_id):
        """The sole executor for every ordinary replenished normal-roll batch."""
        owner = client.normal_roll_action_owner
        if logical_roll_cycle_id != owner.cycle_id:
            return
        reconciling_auto_rolls = (
            owner.state == "executing"
            and logical_roll_cycle_id in {
                getattr(client, "_auto_rolls_ack_ambiguous_cycle_id", None),
                getattr(client, "_auto_rolls_reconcile_cycle_id", None),
            }
        )
        # A callback queued during status parsing may outlive its pending
        # action. Only explicit Auto $rolls reconciliation can re-enter it.
        if not owner.is_pending(logical_roll_cycle_id) and not reconciling_auto_rolls:
            return
        if client.key_limit_hit:
            return
        if (client.is_paused or is_maintenance_active()
                or getattr(client, "_independent_work_between_batches", False)):
            _schedule_owned_normal_action_callback(logical_roll_cycle_id, 10.0)
            return
        if not client.rolling_enabled:
            owner.cancel(logical_roll_cycle_id)
            return
        _prune_normal_action_metadata()
        state = get_normal_roll_cycle_state(client, logical_roll_cycle_id)
        if state is None or state.remaining is None:
            BotLogger.log("Status sync requested: normal-roll count unknown before owned roll action.", preset_name, "DEBUG", client)
            schedule_private_roll_count_sync(
                logical_roll_cycle_id,
                datetime.datetime.now(timezone.utc),
                reason="normal-action-count-unknown",
            )
            _schedule_owned_normal_action_callback(logical_roll_cycle_id, 10.0)
            return
        if state.count_uncertain:
            if roll_cycle_needs_authoritative_reconcile(state):
                request_roll_count_reconciliation(logical_roll_cycle_id)
                BotLogger.log("Status sync requested: confirmed normal-roll count ambiguity.", preset_name, "DEBUG", client)
            else:
                BotLogger.log("Waiting for a pending boundary roll result before count reconciliation.", preset_name, "DEBUG", client)
            _schedule_owned_normal_action_callback(logical_roll_cycle_id, 10.0)
            return
        if normal_roll_action_state_is_dirty(client, logical_roll_cycle_id) and not reconciling_auto_rolls:
            if "normal-action-ambiguity" not in status_refresh_reasons(client):
                BotLogger.log("Status sync requested: ambiguity before owned roll action.", preset_name, "DEBUG", client)
                refresh_fields = {"claim", "rolls"} if getattr(client, "time_rolls_to_claim_reset", False) else {"rolls"}
                request_status_refresh(refresh_fields, reason="normal-action-ambiguity", urgent=True)
            _schedule_owned_normal_action_callback(logical_roll_cycle_id, 10.0)
            return
        channel = _get_command_channel() or getattr(client, "_main_channel", None)
        if channel is None:
            _schedule_owned_normal_action_callback(logical_roll_cycle_id, 15.0)
            return
        if not reconciling_auto_rolls:
            if not await refresh_status_before_rolls(channel, logical_roll_cycle_id):
                _schedule_owned_normal_action_callback(logical_roll_cycle_id, 10.0)
                return
            # A status request may cross a reset or observe manual roll usage.
            state = get_normal_roll_cycle_state(client, logical_roll_cycle_id)
            if owner.cycle_id != logical_roll_cycle_id or state is None or state.count_uncertain:
                return
            lurker_hold_seconds = owned_roll_lurker_hold_seconds()
            if lurker_hold_seconds > 0:
                _schedule_owned_normal_action_callback(
                    logical_roll_cycle_id, lurker_hold_seconds, replace_existing=True,
                )
                return
            if await play_sphere_boards_before_batch(channel, logical_roll_cycle_id):
                # Boards can take minutes: recheck everything from the top.
                _schedule_owned_normal_action_callback(
                    logical_roll_cycle_id, replace_existing=True,
                )
                return
        roll_count = max(0, int(state.remaining))
        if reconciling_auto_rolls:
            # The just-received authoritative $tu is the only evidence used to
            # continue after a delivered-or-ambiguous $rolls command.
            client._auto_rolls_ack_ambiguous_cycle_id = None
            client._auto_rolls_reconcile_cycle_id = None
            client._rolls_ack_retry_after = 0.0
            post_batch_rolls_decision = "already-used"
            client._preserve_collected_rolls = True
        else:
            if not owner.start(logical_roll_cycle_id):
                return
            post_batch_rolls_decision = None

        client._normal_roll_transaction_cycle_id = logical_roll_cycle_id
        if roll_count > 0:
            client.rolls_left = roll_count
            await start_roll_commands(
                client, channel, roll_count,
                client.current_min_kakera_for_roll_claim == 0,
                client.key_mode and not client.rt_available and not client.claim_right_available,
                logical_roll_cycle_id,
            )
            if owner.cycle_id != logical_roll_cycle_id or owner.state != "executing":
                client._normal_roll_transaction_cycle_id = None
                return

        if post_batch_rolls_decision is None:
            post_batch_rolls_decision = "key-limit" if client.key_limit_hit else evaluate_daily_rolls()
        if post_batch_rolls_decision == "wait-claim-reset":
            BotLogger.log("Auto $rolls: waiting for locally predicted claim cycle.", preset_name, "DEBUG", client)
            if client.collected_rolls:
                try:
                    await handle_mudae_messages(
                        client, channel, client.collected_rolls,
                        client.current_min_kakera_for_roll_claim == 0,
                        client.key_mode and not client.rt_available and not client.claim_right_available,
                    )
                except Exception as e:
                    BotLogger.log(f"Defer-roll processing error: {e}", preset_name, "ERROR")
                client.collected_rolls.clear()
            owner.defer(logical_roll_cycle_id)
            client._normal_roll_transaction_cycle_id = None
            return
        if post_batch_rolls_decision == "execute":
            BotLogger.log("Auto $rolls: current normal batch settled; using the item in the same transaction.", preset_name, "INFO")

            def record_rolls_sent(_message):
                # A missing ACK does not make a delivered item safe to repeat.
                # Reconcile the actual rolls with $tu, once for this interval.
                client.rolls_used_cycle_id = logical_roll_cycle_id

            if not await send_mudae_reaction_command(
                channel, f"{client.mudae_prefix}rolls", automation_command_name="rolls",
                on_sent=record_rolls_sent,
            ):
                client._rolls_ack_retry_after = time.monotonic() + 30.0
                client._auto_rolls_ack_ambiguous_cycle_id = logical_roll_cycle_id
                request_status_refresh({"rolls"}, reason="auto-rolls-ack-ambiguous", urgent=True)
                if client.collected_rolls:
                    try:
                        await handle_mudae_messages(
                            client, channel, client.collected_rolls,
                            client.current_min_kakera_for_roll_claim == 0,
                            client.key_mode and not client.rt_available and not client.claim_right_available,
                        )
                    except Exception as e:
                        BotLogger.log(f"Defer-roll processing error: {e}", preset_name, "ERROR")
                    client.collected_rolls.clear()
                return
            client._rolls_ack_retry_after = 0.0
            client.rolls_item_used_count += 1
            client.rolls_used_cycle_id = logical_roll_cycle_id
            client._rolls_item_limit_cycle_id = logical_roll_cycle_id
            client.rolls_used_this_interval_utc = client.roll_reset_at_utc
            client._rolls_item_limit_reset_at_utc = client.roll_reset_at_utc
            client._auto_rolls_reconcile_cycle_id = logical_roll_cycle_id
            request_status_refresh({"rolls"}, reason="auto-rolls-command-acknowledged", urgent=True)
            return

        if client.collected_rolls:
            try:
                await handle_mudae_messages(
                    client, channel, client.collected_rolls,
                    client.current_min_kakera_for_roll_claim == 0,
                    client.key_mode and not client.rt_available and not client.claim_right_available,
                )
            except Exception as e:
                BotLogger.log(f"Defer-roll processing error: {e}", preset_name, "ERROR")
            client.collected_rolls.clear()

        client._normal_roll_transaction_cycle_id = None
        await complete_owned_normal_roll_transaction(logical_roll_cycle_id, channel)

    def _prune_normal_action_metadata():
        states = getattr(client, "_normal_roll_cycle_state", {})
        active_cycles = {
            client.current_roll_cycle_id,
            client.normal_roll_action_owner.cycle_id,
            client.normal_roll_action_owner.queued_cycle_id,
            getattr(client, "_auto_rolls_ack_ambiguous_cycle_id", None),
            getattr(client, "_auto_rolls_reconcile_cycle_id", None),
            getattr(client, "_active_normal_roll_cycle_id", None),
            getattr(client, "_normal_roll_handoff_from_cycle_id", None),
            getattr(client, "_roll_count_sync_cycle_id", None),
            getattr(client, "_roll_count_sync_requested_cycle_id", None),
        }
        active_cycles.update(
            cid for cid, st in states.items() if getattr(st, "count_uncertain", False)
        )
        active_cycles.update(
            info.get("affected_cycle_id")
            for info in getattr(client, "_pending_boundary_roll_origins", {}).values()
            if info.get("affected_cycle_id") is not None
        )
        active_cycles.discard(None)
        for cid in list(client._normal_roll_cycle_state.keys()):
            if cid not in active_cycles:
                client._normal_roll_cycle_state.pop(cid, None)
        for cid in list(client._normal_roll_action_roll_counts.keys()):
            if cid not in active_cycles:
                client._normal_roll_action_roll_counts.pop(cid, None)
        for cid in list(client._normal_roll_action_scheduled_triggers):
            if cid not in active_cycles:
                client._normal_roll_action_scheduled_triggers.discard(cid)
        now_m = time.monotonic()
        for tok, info in list(getattr(client, "_pending_boundary_roll_origins", {}).items()):
            if info.get("expires_at", 0) < now_m or info.get("affected_cycle_id") not in active_cycles:
                info_popped = client._pending_boundary_roll_origins.pop(tok, None)
                if info_popped is not None:
                    affected_cycle = info_popped.get("affected_cycle_id")
                    if affected_cycle is not None:
                        remove_roll_cycle_uncertainty(client, affected_cycle, ("pending-boundary-origin", tok))
                        if info_popped.get("expires_at", 0) < now_m:
                            add_roll_cycle_uncertainty(
                                client,
                                affected_cycle,
                                ("boundary-origin-timeout", tok),
                                reason="pending-origin-timeout",
                            )
                            request_roll_count_reconciliation(affected_cycle)

    def schedule_private_roll_count_sync(
        logical_roll_cycle_id,
        boundary_utc,
        *,
        reason="roll-count-unknown",
    ):
        """Request one private /tu; check_status owns its timing variation."""
        if logical_roll_cycle_id is None:
            return
        if not getattr(client, "rolling_enabled", True):
            return
        if getattr(client, "time_rolls_to_claim_reset", False) and not getattr(client, "claim_right_available", False):
            claim_reset = getattr(client, "next_claim_reset_at_utc", None)
            now_ref = boundary_utc or datetime.datetime.now(timezone.utc)
            if claim_reset is not None and (claim_reset - now_ref).total_seconds() / 60.0 > 60.0:
                return

        boundary_dt = boundary_utc or datetime.datetime.now(timezone.utc)
        now_dt = datetime.datetime.now(timezone.utc)
        seed_material = (
            str(preset_name or getattr(client.user, "id", "")),
            getattr(client.user, "id", 0),
            getattr(client, "target_channel_id", 0),
            logical_roll_cycle_id,
            "private-roll-count-sync",
        )
        digest = hashlib.sha256(repr(seed_material).encode("utf-8")).digest()
        fraction = int.from_bytes(digest[:8], "big") / (2**64)
        delay_seconds = 0.5 + fraction * 2.5
        candidate_utc = boundary_dt + datetime.timedelta(seconds=delay_seconds)

        existing_cid = getattr(client, "_roll_count_sync_cycle_id", None)
        existing_handle = getattr(client, "_roll_count_sync_handle", None)
        if existing_cid == logical_roll_cycle_id:
            if getattr(client, "_roll_count_sync_requested_cycle_id", None) == logical_roll_cycle_id:
                return
            if (
                "rolls" in status_dirty_fields(client)
                or getattr(client, "_pending_status_request", None) is not None
                or getattr(client, "_tu_in_flight", False)
            ):
                return
            if existing_handle is not None and not existing_handle.cancelled():
                return

        if existing_handle is not None and not existing_handle.cancelled():
            existing_handle.cancel()
        client._roll_count_sync_handle = None
        if existing_cid != logical_roll_cycle_id:
            client._roll_count_sync_requested_cycle_id = None

        client._roll_count_sync_cycle_id = logical_roll_cycle_id
        client._roll_count_sync_at_utc = candidate_utc
        delay = max(0.1, (candidate_utc - now_dt).total_seconds())

        def run_private_roll_count_sync():
            client._roll_count_sync_handle = None
            cycle_id = getattr(client, "_roll_count_sync_cycle_id", None)
            if cycle_id is None or cycle_id != client.current_roll_cycle_id:
                client._roll_count_sync_cycle_id = None
                client._roll_count_sync_at_utc = None
                if getattr(client, "_roll_count_sync_requested_cycle_id", None) == cycle_id:
                    client._roll_count_sync_requested_cycle_id = None
                return
            if not getattr(client, "rolling_enabled", True):
                client._roll_count_sync_cycle_id = None
                client._roll_count_sync_at_utc = None
                if getattr(client, "_roll_count_sync_requested_cycle_id", None) == cycle_id:
                    client._roll_count_sync_requested_cycle_id = None
                return
            if getattr(client, "time_rolls_to_claim_reset", False) and not getattr(client, "claim_right_available", False):
                claim_reset = getattr(client, "next_claim_reset_at_utc", None)
                if claim_reset is not None and (claim_reset - datetime.datetime.now(timezone.utc)).total_seconds() / 60.0 > 60.0:
                    client._roll_count_sync_cycle_id = None
                    client._roll_count_sync_at_utc = None
                    if getattr(client, "_roll_count_sync_requested_cycle_id", None) == cycle_id:
                        client._roll_count_sync_requested_cycle_id = None
                    return
            state = get_normal_roll_cycle_state(client, cycle_id)
            if state is None or (state.remaining is not None and not state.count_uncertain):
                client._roll_count_sync_cycle_id = None
                client._roll_count_sync_at_utc = None
                if getattr(client, "_roll_count_sync_requested_cycle_id", None) == cycle_id:
                    client._roll_count_sync_requested_cycle_id = None
                return
            if client.normal_roll_action_owner.state == "executing":
                client._roll_count_sync_handle = client.loop.call_later(
                    10.0, run_private_roll_count_sync
                )
                return
            request_private_roll_count_sync_now(cycle_id)

        client._roll_count_sync_handle = client.loop.call_later(delay, run_private_roll_count_sync)
        BotLogger.log(
            f"Scheduled private roll count sync in {max(0, round(delay))}s for cycle {logical_roll_cycle_id}.",
            preset_name,
            "DEBUG",
            client,
        )

    client._schedule_private_roll_count_sync = schedule_private_roll_count_sync

    def schedule_owned_normal_roll_action(
        logical_roll_cycle_id,
        boundary_utc,
        *,
        scheduled_trigger=False,
        status_refreshed=False,
    ):
        """Schedule the one normal action for either fresh $tu or local prediction."""
        if logical_roll_cycle_id is None:
            return
        _prune_normal_action_metadata()
        actual_now_utc = datetime.datetime.now(timezone.utc)
        if normal_roll_window_is_deferred(
            client,
            logical_roll_cycle_id,
            getattr(client, "roll_reset_at_utc", None),
        ):
            return
        state = get_normal_roll_cycle_state(client, logical_roll_cycle_id)
        owner = client.normal_roll_action_owner
        if state is None or state.remaining is None:
            if state is None or not state.remaining_authoritative:
                schedule_private_roll_count_sync(logical_roll_cycle_id, boundary_utc, reason="roll-count-unknown")
            return
        roll_count = normal_roll_schedule_count(state)
        if roll_count <= 0 and not client.auto_rolls_enabled:
            return
        if owner.is_waiting_claim(logical_roll_cycle_id) and (
            client.claim_right_available
            or (roll_count > 0 and (scheduled_trigger or client.key_mode or client.rt_available))
        ):
            owner.resume_claim(logical_roll_cycle_id)
        if scheduled_trigger:
            client._normal_roll_action_scheduled_triggers.add(logical_roll_cycle_id)
        if (
            owner.state == "executing" and owner.cycle_id == logical_roll_cycle_id
            and logical_roll_cycle_id in {
                getattr(client, "_auto_rolls_ack_ambiguous_cycle_id", None),
                getattr(client, "_auto_rolls_reconcile_cycle_id", None),
            }
        ):
            _schedule_owned_normal_action_callback(logical_roll_cycle_id)
            return
        latest_action, fits_before_reset = normal_roll_start_window(
            actual_now_utc, client.roll_reset_at_utc, roll_count,
            client.roll_speed, client.use_slash_rolls,
            pre_roll_seconds=NORMAL_ROLL_PREROLL_RESERVE_SECONDS,
        )
        has_usable_window = (
            fits_before_reset
            or normal_roll_has_usable_window(
                actual_now_utc,
                client.roll_reset_at_utc,
                client.roll_speed,
                client.use_slash_rolls,
                pre_roll_seconds=NORMAL_ROLL_PREROLL_RESERVE_SECONDS,
            )
        )
        crosses_reset = not fits_before_reset and has_usable_window
        if (scheduled_trigger or status_refreshed) and owner.is_pending(logical_roll_cycle_id):
            if not has_usable_window:
                if defer_owned_normal_roll_window(logical_roll_cycle_id):
                    BotLogger.log("Scheduled roll is too late to finish safely; deferring to the next cycle.", preset_name, "WARN", client)
                return
            # A fresh status response or explicit schedule releases the same
            # owner immediately; channel patience still runs before rolling.
            owner.deadline_utc = actual_now_utc
            owner.timing.deadline_utc = actual_now_utc
            existing = getattr(client, "_predicted_roll_action_handle", None)
            if existing is not None and not existing.cancelled():
                existing.cancel()
            if crosses_reset and owner.mark_boundary_aware(logical_roll_cycle_id):
                BotLogger.log(
                    "Timing Variation: batch crosses the next reset; starting with reset-aware handoff.",
                    preset_name,
                    "DEBUG",
                    client,
                )
            _schedule_owned_normal_action_callback(logical_roll_cycle_id)
            return
        action_at, created = owner.schedule(
            cycle_id=logical_roll_cycle_id,
            now_utc=boundary_utc,
            latest_action_at_utc=latest_action,
        )
        if not has_usable_window and owner.is_pending(logical_roll_cycle_id):
            if defer_owned_normal_roll_window(logical_roll_cycle_id):
                BotLogger.log(
                    "Timing Variation: no safe batch window remains; deferring normal rolls to the next cycle.",
                    preset_name, "WARN", client,
                )
            return
        if action_at is None or not owner.is_pending(logical_roll_cycle_id):
            return
        if crosses_reset and owner.mark_boundary_aware(logical_roll_cycle_id):
            BotLogger.log(
                "Timing Variation: batch crosses the next reset; starting with reset-aware handoff.",
                preset_name,
                "DEBUG",
                client,
            )
        _schedule_owned_normal_action_callback(
            logical_roll_cycle_id,
            (action_at - datetime.datetime.now(timezone.utc)).total_seconds(),
        )
        if created:
            BotLogger.log("Owned normal action ready; checking status and channel inactivity.", preset_name, "DEBUG", client)

    client._schedule_owned_normal_roll_action = schedule_owned_normal_roll_action

    def advance_predicted_reset_cycles(now_utc=None):
        """Advance anchors and hand the normal-roll lane across each boundary once."""
        now_utc = now_utc or datetime.datetime.now(timezone.utc)
        advanced = set()
        claim_anchor = getattr(client, "claim_reset_anchor", None)
        if claim_anchor is not None:
            for cycle_id, _boundary in claim_anchor.advance_through(now_utc):
                advanced.add("claim")
                client.current_claim_cycle_id = cycle_id
                client.next_claim_reset_at_utc = claim_anchor.next_boundary_at_utc
                client.claim_right_available = True
                client.claim_cooldown_until_utc = None
                # A panic-window bypass belonged to the cycle that just ended.
                client.current_min_kakera_for_roll_claim = client.min_kakera
                clear_status_dirty(client, {"claim"})
                BotLogger.log("Reset prediction: claim cycle advanced locally.", preset_name, "DEBUG", client)
        roll_anchor = getattr(client, "roll_reset_anchor", None)
        if roll_anchor is not None:
            for cycle_id, boundary in roll_anchor.advance_through(now_utc):
                advanced.add("rolls")
                previous_cycle_id = getattr(client, "current_roll_cycle_id", None)
                owner = getattr(client, "normal_roll_action_owner", None)
                owner_was_waiting_claim = bool(
                    owner is not None
                    and owner.cycle_id == previous_cycle_id
                    and owner.state == "waiting_claim"
                )
                active_cycle_id = getattr(client, "_active_normal_roll_cycle_id", None)
                handoff_source_cycle_id = (
                    active_cycle_id
                    if active_cycle_id is not None and active_cycle_id != cycle_id
                    else (
                        owner.cycle_id
                        if owner is not None
                        and owner.state == "executing"
                        and owner.cycle_id != cycle_id
                        else previous_cycle_id
                    )
                )
                if (
                    owner is not None
                    and previous_cycle_id is not None
                    and owner.cycle_id == previous_cycle_id
                    and owner.state in {"pending", "waiting_claim"}
                    and owner.handoff_pending(previous_cycle_id, cycle_id)
                ):
                    # A pending old-cycle callback must not wake after reset.
                    # Rebinding the owner makes both that callback and a stale
                    # claim-reset wake fail their cycle checks.
                    predicted_cycle_id = getattr(client, "_predicted_roll_action_cycle_id", None)
                    if predicted_cycle_id == previous_cycle_id:
                        handle = getattr(client, "_predicted_roll_action_handle", None)
                        if handle is not None and not handle.cancelled():
                            handle.cancel()
                        client._predicted_roll_action_handle = None
                        client._predicted_roll_action_cycle_id = None
                    getattr(client, "_normal_roll_action_scheduled_triggers", set()).discard(
                        previous_cycle_id
                    )
                    if owner_was_waiting_claim:
                        claim_wake = getattr(client, "_daily_rolls_claim_wake_handle", None)
                        if claim_wake is not None and not claim_wake.cancelled():
                            claim_wake.cancel()
                        client._daily_rolls_claim_wake_handle = None
                        client._daily_rolls_claim_wake_at_utc = None
                if (
                    handoff_source_cycle_id is not None
                    and handoff_source_cycle_id != cycle_id
                ):
                    client._normal_roll_handoff_from_cycle_id = handoff_source_cycle_id
                    client._normal_roll_handoff_to_cycle_id = cycle_id
                    client._normal_roll_handoff_boundary_utc = boundary
                client.current_roll_cycle_id = cycle_id
                client.roll_reset_at_utc = roll_anchor.next_boundary_at_utc
                state = get_normal_roll_cycle_state(client, cycle_id)
                had_uncertainty = state.count_uncertain
                known_consumed_before = int(state.known_consumed or 0)
                state.proven_fresh = (not had_uncertainty and known_consumed_before == 0)
                state.known_consumed = known_consumed_before
                if (
                    client.normal_roll_replenishment_capacity_confidence
                    and client.normal_roll_replenishment_capacity is not None
                    and state.proven_fresh
                ):
                    next_cycle_roll_count = max(0, int(client.normal_roll_replenishment_capacity or 0))
                    if not state.remaining_authoritative or state.remaining is None:
                        state.remaining = next_cycle_roll_count
                        state.remaining_authoritative = False
                    else:
                        next_cycle_roll_count = max(0, int(state.remaining))
                    client._normal_roll_action_roll_counts[cycle_id] = next_cycle_roll_count
                    if owner is None or client.normal_roll_action_owner.state != "executing":
                        client.rolls_left = next_cycle_roll_count + max(
                            0,
                            int(getattr(client, "_local_extra_rolls_pending", 0) or 0),
                        )
                    client.predicted_roll_state_valid = not state.count_uncertain
                    clear_status_dirty(client, {"rolls"})
                else:
                    state.remaining = None
                    state.remaining_authoritative = False
                    if owner is None or client.normal_roll_action_owner.state != "executing":
                        # Unsent normal rolls belong to the old cycle.  Only
                        # separately tracked Kakera extras can survive without
                        # an authoritative successor count.
                        client.rolls_left = max(
                            0,
                            int(getattr(client, "_local_extra_rolls_pending", 0) or 0),
                        )
                    client.predicted_roll_state_valid = False
                    client._normal_roll_action_roll_counts.pop(cycle_id, None)
                    clear_status_dirty(client, {"rolls"})
                client.predicted_roll_cycle_id = cycle_id
                client.us_pulled_this_cycle = 0
                client.us_failed_this_cycle = False
                BotLogger.log("Reset prediction: roll cycle advanced locally.", preset_name, "DEBUG", client)
                schedule_owned_normal_roll_action(cycle_id, boundary)
        _prune_normal_action_metadata()
        return advanced

    client._advance_predicted_reset_cycles = advance_predicted_reset_cycles
    client._scheduled_dk_wake_due = scheduled_dk_wake_due

    def reconcile_authoritative_current_roll_count(
        remaining,
        *,
        observation_kind,
        observed_at_utc=None,
        base_normal_remaining=None,
        material_reanchor=False,
    ):
        return reconcile_authoritative_roll_count_state_only(
            client,
            remaining,
            observation_kind=observation_kind,
            observed_at_utc=observed_at_utc,
            base_normal_remaining=base_normal_remaining,
            material_reanchor=material_reanchor,
            rearm_existing_owner=lambda cycle_id, deadline_utc: (
                schedule_owned_normal_roll_action(
                    cycle_id,
                    deadline_utc,
                )
            ),
        )

    def schedule_periodic_sanity_sync(now_utc=None):
        """Choose one stable, non-boundary verification time per anchor set."""
        now_utc = now_utc or datetime.datetime.now(timezone.utc)
        if not (client.roll_reset_anchor.confidence and client.claim_reset_anchor.confidence):
            return None
        existing = getattr(client, "_sanity_sync_at_utc", None)
        if existing is not None and existing > now_utc:
            return existing
        roll_seconds = max(60.0, float(client.roll_interval) * 60.0)
        anchor_stamp = int(client.roll_reset_anchor.anchor_at_utc.timestamp())
        seed_material = (
            str(preset_name or getattr(client.user, "id", "")),
            getattr(client.user, "id", 0),
            getattr(client, "target_channel_id", 0),
            anchor_stamp,
        )
        digest = hashlib.sha256(repr(seed_material).encode("utf-8")).digest()
        fraction = int.from_bytes(digest[:8], "big") / (2**64)
        offset = (fraction * (roll_seconds * 0.6)) + (roll_seconds * 0.2)
        candidate, _guard = bounded_sanity_deadline(
            now_utc, client.roll_reset_anchor, client.claim_reset_anchor, offset,
        )
        if client.normal_roll_action_owner.state == "executing":
            candidate += datetime.timedelta(seconds=roll_seconds)
        candidate = ensure_sanity_deadline_safe(
            candidate, client.roll_reset_anchor, client.claim_reset_anchor, _guard,
        )
        client._sanity_sync_at_utc = candidate
        return candidate

    def pending_roll_work(proceed_to_rolls=True):
        if not client.rolling_enabled or not proceed_to_rolls:
            return False, False, False
        pending_rolls = evaluate_daily_rolls() == "execute"
        power = get_current_dk_power()
        pending_us = (client.auto_us_enabled and not client._us_in_flight
                      and time.monotonic() >= client._us_retry_after
                      and not (client.auto_us_stop_on_claim and not client.claim_right_available
                               and not alt_claim_counts())
                      and not (client.auto_us_limit > 0 and client.us_pulled_this_cycle >= client.auto_us_limit)
                      and not client.us_failed_this_cycle)
        # process_mk_rolls stops at a claim interrupt; counting $mk as ready
        # then made check_status return at once and resend $tu every cycle.
        pending_mk = (client.auto_mk_enabled and not client.interrupt_rolling
                      and client.mk_rolls_left > 0 and power is not None and
                      (client.mk_bypass_power_check or (power >= client.max_dk_power if client.auto_mk_full_power_only else power >= client.dk_consumption)))
        return pending_rolls, pending_us, pending_mk

    client._pending_roll_work = pending_roll_work

    def claim_critical_work_pending():
        """Whether unrelated sphere boards must yield to claim/roll settlement."""
        return bool(
            getattr(client, "is_claiming", False)
            or getattr(client, "pending_claim", None) is not None
            or getattr(client, "is_actively_rolling", False)
            or (client.rolling_enabled and getattr(client, "_local_extra_rolls_pending", 0) > 0)
            or getattr(client, "_pending_mk_roll", None) is not None
            or getattr(client, "_normal_roll_transaction_cycle_id", None) is not None
            or client.normal_roll_action_owner.state == "executing"
            or (client.normal_roll_action_owner.state == "pending"
                and not getattr(client, "_independent_work_between_batches", False))
            or getattr(client, "collected_rolls", None)
            or getattr(client, "_claim_reset_rolls_pending", False)
        )

    async def run_independent_known_work(channel, current_cycle_id):
        """Run due work whose prerequisites do not require a fresh /tu."""
        if claim_critical_work_pending():
            # Serialization alone still permits semantic interleaving. A live
            # roll batch owns the visible Mudae command lane until it releases.
            client._deferred_independent_known_work = True
            return False
        power = get_current_dk_power()
        if (
            client.auto_mk_enabled and client.mk_rolls_left > 0 and power is not None
            and (client.mk_bypass_power_check or power >= client.dk_consumption)
        ):
            await process_mk_rolls(client, channel, current_cycle_id)
        if client.auto_p_enabled and client.p_available:
            if await guarded_send(channel, f"{client.mudae_prefix}p"):
                client.p_available = False
                client.next_p_claim_at_utc = (
                    datetime.datetime.now(timezone.utc) + datetime.timedelta(hours=2)
                ).replace(second=0, microsecond=0)
                schedule_points_refresh(client.next_p_claim_at_utc)
        await client.sphere_runtime.run_available_sphere_games(channel)
        return True

    async def drain_deferred_independent_work(channel):
        if not getattr(client, "_deferred_independent_known_work", False):
            return False
        if claim_critical_work_pending():
            return False
        client._deferred_independent_known_work = False
        return await run_independent_known_work(channel, client.current_roll_cycle_id)

    def request_hourly_status_refresh():
        if (client.hourly_tu_refresh and client.last_tu_query_utc is not None
                and (datetime.datetime.now(timezone.utc) - client.last_tu_query_utc).total_seconds() >= 3600):
            request_status_refresh({"claim", "rolls", "dk", "points"}, reason="hourly-tu-refresh")

    def note_tu_totals(tu_content):
        totals = client.account_totals
        before = (totals.kakera, totals.spheres)
        parsed = totals.apply_tu(tu_content)
        if (parsed.kakera, parsed.spheres) != before:
            BotLogger.log(f"Totals: {totals.describe()} (from $tu)", preset_name, "INFO")
        if client.auto_give_kakera and parsed.kakera is not None:
            schedule_auto_give("$tu")

    async def check_status(client, channel, mudae_prefix, proceed_to_rolls: bool = True, scheduler_cycle_id=None):
        request_hourly_status_refresh()
        if client.is_paused or key_limit_blocks(client, AREA_OTHER) or is_maintenance_active(): return
        if getattr(client, 'is_claiming', False): return
        if getattr(client, 'is_processing_cycle', False): return
        if (
            float(getattr(client, '_status_cycle_not_before_monotonic', 0.0) or 0.0) > time.monotonic()
            and not status_dirty_fields(client)
            and not client.scheduled_roll_due
            and not getattr(client, '_local_extra_rolls_pending', 0)
            and not getattr(client, '_claim_reset_rolls_pending', False)
        ):
            return
        client._status_cycle_not_before_monotonic = 0.0
        client.is_processing_cycle = True

        can_claim = False
        claim_ready = False
        wait_time = 0

        update_dynamic_thresholds()

        try:
            now_utc = datetime.datetime.now(datetime.timezone.utc)
            # A $tu the player just sent, or the keyboard's T, gets a status
            # check now even where the bot would otherwise wait.
            forced_status = take_manual_tu_snapshot() is not None or bool(getattr(client, "_forced_tu_requested", False))
            manual_sync_at = getattr(client, "_manual_roll_sync_at_utc", None)
            if manual_sync_at is not None and now_utc < manual_sync_at and not forced_status:
                return
            if manual_sync_at is not None:
                client._manual_roll_sync_at_utc = None
                mark_status_dirty(client, {"rolls"}, reason="manual-roll-activity")
            # A trusted reset anchor is sufficient to move local state at the
            # exact boundary.  Do this before cache/dirty handling so the
            # scheduler never manufactures a status query merely because an
            # otherwise predictable interval elapsed.
            locally_advanced = advance_predicted_reset_cycles(now_utc)
            local_boundary_wake = bool(getattr(client, "_local_boundary_wake_pending", False))
            client._local_boundary_wake_pending = False
            action_owner = client.normal_roll_action_owner
            sanity_due = getattr(client, "_sanity_sync_at_utc", None)
            if (
                sanity_due is not None and now_utc >= sanity_due
                and action_owner.state not in {"pending", "waiting_claim", "executing", "deferred_window"}
                and not status_dirty_fields(client)
            ):
                client._sanity_sync_at_utc = None
                mark_status_dirty(client, {"claim", "rolls"}, reason="periodic-sanity")
            roll_action_state_dirty = normal_roll_action_state_is_dirty(
                client, client.current_roll_cycle_id
            )
            action_status_policy = normal_action_status_policy(
                owner_cycle_id=action_owner.cycle_id,
                current_roll_cycle_id=client.current_roll_cycle_id,
                owner_state=action_owner.state,
                state_dirty=roll_action_state_dirty,
                reconciliation_cycle_ids={
                    getattr(client, "_auto_rolls_ack_ambiguous_cycle_id", None),
                    getattr(client, "_auto_rolls_reconcile_cycle_id", None),
                },
            )
            suppress_physical_tu = action_status_policy in {"suppress-routine", "defer-executing"}
            dk_wake_due = action_status_policy != "defer-executing" and scheduled_dk_wake_due()
            if dk_wake_due:
                suppress_physical_tu = False
            private_count_sync_pending = bool(
                getattr(client, "last_tu_snapshot_complete", False)
                and getattr(client, "_roll_count_sync_cycle_id", None) == client.current_roll_cycle_id
                and getattr(client, "_roll_count_sync_handle", None) is not None
                and not client._roll_count_sync_handle.cancelled()
            )
            if private_count_sync_pending and not dk_wake_due:
                # A due $dk minute cannot wait for the private sync, which may
                # only run with the next roll reset.
                suppress_physical_tu = True
            if (locally_advanced or local_boundary_wake) and not status_dirty_fields(client):
                # The action callback owns the visible Discord work.  Returning
                # here is what prevents a predictable internal wake from
                # becoming an exact-boundary `/tu`.
                suppress_physical_tu = True
            if scheduler_cycle_id is None:
                scheduler_cycle_id = time.time()
                client.active_cycle_id = scheduler_cycle_id
            cmd_channel = await _resolve_administrative_command_channel(channel)

            if suppress_physical_tu and not client._pre_roll_status_required and not forced_status:
                target_cycle = client.current_roll_cycle_id or action_owner.cycle_id
                if action_status_policy == "suppress-routine":
                    scheduled_trigger = bool(client.scheduled_roll_due and client.rolling_enabled and proceed_to_rolls)
                    if action_owner.is_pending(target_cycle) or (
                        scheduled_trigger and action_owner.is_waiting_claim(target_cycle)
                    ):
                        # Transfer an explicit schedule to the existing owner,
                        # including one waiting for claim, rather than leaving
                        # a stale due flag to force another status query later.
                        schedule_owned_normal_roll_action(
                            target_cycle, now_utc, scheduled_trigger=scheduled_trigger,
                        )
                    if scheduled_trigger:
                        client.scheduled_roll_due = False
                elif private_count_sync_pending and action_owner.is_pending(target_cycle):
                    # Recheck queue depth while the one target-aligned private
                    # sync is pending. This may only advance its preparation
                    # slot; it cannot introduce another $tu request.
                    schedule_owned_normal_roll_action(target_cycle, now_utc)
                await run_independent_known_work(cmd_channel, scheduler_cycle_id)
                return

            local_extra_rolls = int(getattr(client, '_local_extra_rolls_pending', 0))
            if local_extra_rolls > 0 and client.rolls_left <= 0:
                client._local_extra_rolls_pending = 0
            elif (local_extra_rolls > 0 and client.rolling_enabled and proceed_to_rolls
                  and not status_dirty_fields(client) and not client.scheduled_roll_due):
                client._local_extra_rolls_pending = 0
                BotLogger.log(f"Rolling {client.rolls_left} locally confirmed bonus roll(s) without another $tu.", preset_name, "INFO")
                # Locally confirmed saved/bonus rolls are a distinct flow, not
                # a replenished normal-cycle action; never pass a scheduler ID
                # into NormalRollActionOwner cleanup.
                await start_roll_commands(
                    client,
                    channel,
                    client.rolls_left,
                    client.current_min_kakera_for_roll_claim == 0,
                    client.key_mode and not client.rt_available and not client.claim_right_available,
                    None,
                    is_us_pull=True,
                )
                return

            can_bypass = False
            cache_seconds_remaining = 0.0
            if client.last_tu_snapshot_complete and client.last_tu_query_utc is not None and not status_dirty_fields(client) and not client.scheduled_roll_due:
                cache_seconds_remaining = tu_cache_seconds_remaining(
                    client.last_tu_query_utc,
                    now_utc,
                )
                is_before_claim = client.next_claim_reset_at_utc is None or now_utc < client.next_claim_reset_at_utc
                is_before_roll = client.roll_reset_at_utc is None or now_utc < client.roll_reset_at_utc
                # Predicted boundaries must not extend an exhausted snapshot forever.
                if cache_seconds_remaining > 0:
                    state = get_normal_roll_cycle_state(client, client.current_roll_cycle_id)
                    has_unknown_rolls = state is not None and (state.remaining is None or state.count_uncertain)
                    if is_before_claim and is_before_roll and client.rolls_left <= 0 and not has_unknown_rolls:
                        can_bypass = True
                        claim_reset_m_check = (
                            max(0.0, (client.next_claim_reset_at_utc - now_utc).total_seconds() / 60.0)
                            if client.next_claim_reset_at_utc
                            else None
                        )
                        if (
                            client.time_rolls_to_claim_reset
                            and not client.claim_right_available
                            and claim_reset_m_check is not None
                            and claim_reset_m_check <= 60.0
                        ):
                            can_bypass = False
                        pending_rolls, pending_us, pending_mk = pending_roll_work(proceed_to_rolls)
                        if pending_rolls or pending_us or pending_mk:
                            can_bypass = False
                        sphere_retry_due = any(
                            enabled
                            and client.sphere_game_counts.get(kind, 0) > 0
                            and time.monotonic() >= client._sphere_game_retry_after.get(kind, 0.0)
                            for kind, enabled in (
                                (kind, getattr(client, f"auto_{kind}_enabled", False))
                                for kind in SPHERE_GAME_KINDS
                            )
                        )
                        sphere_refill_due = bool(
                            any_sphere_game_enabled(client)
                            and client.sphere_game_refill_at_utc is not None
                            and now_utc >= client.sphere_game_refill_at_utc
                        )
                        if sphere_retry_due or sphere_refill_due:
                            can_bypass = False

            if can_bypass and not client._pre_roll_status_required and not forced_status:
                BotLogger.log("Skipping $tu (using cached status).", preset_name, "CHECK")
                claim_reset_m = max(0.0, (client.next_claim_reset_at_utc - now_utc).total_seconds() / 60.0) if client.next_claim_reset_at_utc else 0.0
                roll_reset_m = max(0.0, (client.roll_reset_at_utc - now_utc).total_seconds() / 60.0) if client.roll_reset_at_utc else 0.0
                wait_time = claim_reset_m if not client.claim_right_available else 0
                if client.rolling_enabled and proceed_to_rolls:
                    choices = [(
                        max(0.05, cache_seconds_remaining / 60.0),
                        "cached status refresh",
                        True,
                        None,
                    )]
                    is_timing_wait_bypass = bool(
                        client.time_rolls_to_claim_reset
                        and not client.claim_right_available
                        and claim_reset_m > 60
                    )
                    if is_timing_wait_bypass:
                        choices.append((float(claim_reset_m - 60), "timing threshold arrival", True, {"rolls"}))
                    else:
                        if wait_time > 0: choices.append((float(wait_time), "claim cooldown", True, {"claim"}))
                        if roll_reset_m > 0: choices.append((float(roll_reset_m), "rolls replenishment", True, {"rolls"}))
                    if choices:
                        choices.sort(key=lambda x: x[0])
                        selected_wait_minutes, selected_reason, hard_deadline, boundary_fields = choices[0]
                        client._status_cycle_not_before_monotonic = time.monotonic() + max(
                            3.0,
                            selected_wait_minutes * 60.0,
                        )
                        await humanized_wait_and_proceed(
                            client,
                            channel,
                            max(0.05, selected_wait_minutes),
                            selected_reason,
                            hard_deadline=hard_deadline,
                            boundary_fields=boundary_fields,
                        )
                    else:
                        client._status_cycle_not_before_monotonic = time.monotonic() + max(
                            3.0,
                            float(client.roll_interval) * 60.0,
                        )
                        await humanized_wait_and_proceed(client, channel, client.roll_interval, "configured roll interval")
                return

            retry_wait = tu_retry_wait(client)
            if retry_wait > 0 and consume_tu_urgent_bypass(client):
                BotLogger.log("Urgent claim/status evidence is bypassing the current $tu backoff once.", preset_name, "CHECK")
                retry_wait = 0
            if retry_wait > 0 and not forced_status:
                now_mono = time.monotonic()
                if now_mono - getattr(client, '_tu_last_defer_log_monotonic', 0.0) >= 15.0:
                    dirty = ", ".join(sorted(status_dirty_fields(client))) or "scheduled status"
                    BotLogger.log(f"Deferring $tu for {retry_wait:.0f}s after an incomplete status update ({dirty}).", preset_name, "INFO")
                    client._tu_last_defer_log_monotonic = now_mono
                return

            required, skip_reason = is_tu_still_required(
                client,
                proceed_to_rolls=client.rolling_enabled,
                is_maintenance_fn=is_maintenance_active,
            )
            if forced_status and not required and not client.is_paused:
                required, skip_reason = True, "requested by the player"
            if not required:
                # Deduplicate repeated skip logs for the same reason in the same cycles
                reason_key = f"{skip_reason}:{getattr(client, 'current_claim_cycle_id', None)}:{getattr(client, 'current_roll_cycle_id', None)}"
                if getattr(client, "_last_tu_skip_reason_key", None) != reason_key:
                    BotLogger.log(
                        f"Skipping $tu; required state already reconciled ({skip_reason}).",
                        preset_name,
                        "DEBUG",
                        client,
                    )
                    client._last_tu_skip_reason_key = reason_key
                return

            # Only the configured random window delays status queries. Account
            # staggering is applied at startup, not again before each $tu.
            # Reuse one target while checks coalesce or retry.
            reasons = status_refresh_reasons(client)
            recovering_claim = bool(
                status_dirty_fields(client) & {"claim", "rt"}
                and (
                    client.pending_claim
                    or any(reason in {
                        "claim-verification-inconclusive", "claim-rejected-cooldown",
                        "manual-rt-ack-timeout", "rt-attempt-inconclusive",
                        "pending-claim-unresolved",
                    } for reason in reasons)
                )
            )
            timing_deadline = getattr(client, "_tu_timing_deadline_utc", None)
            if recovering_claim or forced_status or lurker_panic_window_open(now_utc):
                timing_deadline = now_utc
                client._tu_timing_deadline_utc = timing_deadline
            if timing_deadline is None:
                delay = 0.0
                if client.tu_query_count > 0 and action_owner.state != "executing":
                    if client.humanization_enabled and client.humanization_window_minutes > 0:
                        delay = random.uniform(0, client.humanization_window_minutes * 60)
                timing_deadline = now_utc + datetime.timedelta(seconds=delay)
                if client.rolling_enabled and client.roll_reset_at_utc is not None:
                    state = get_normal_roll_cycle_state(client, client.current_roll_cycle_id)
                    latest_start, _ = normal_roll_start_window(
                        now_utc, client.roll_reset_at_utc, normal_roll_schedule_count(state) or 1,
                        client.roll_speed, client.use_slash_rolls,
                        pre_roll_seconds=NORMAL_ROLL_PREROLL_RESERVE_SECONDS,
                    )
                    timing_deadline = min(timing_deadline, latest_start)
                client._tu_timing_deadline_utc = timing_deadline
                remaining = (timing_deadline - now_utc).total_seconds()
                if remaining > 0:
                    BotLogger.log(
                        f"Timing Variation: waiting {remaining / 60:.1f}m before $tu. "
                        "Available rolls will start after the response when the channel is quiet.",
                        preset_name, "INFO",
                    )
            if now_utc < timing_deadline:
                return

            if not recovering_claim and not forced_status and client.tu_query_count > 0 and client.delay_seconds > 0:
                await _interruptible_sleep(client.delay_seconds)
            reason_text = skip_reason
            tu_may_reconcile_pending_power = any(
                reason == "external-kakera-result-reconcile"
                for reason in reasons
            )
            BotLogger.log(f"Checking $tu... (reason: {reason_text})", preset_name, "CHECK")
            tu_content = None
            tu_power_revision = None
            if client.tu_lock is None: client.tu_lock = asyncio.Lock()
            if client.tu_lock.locked(): return

            async with client.tu_lock:
                request_started_at = datetime.datetime.now(timezone.utc)
                client._tu_last_sent_at_utc = None
                response_future = asyncio.get_running_loop().create_future()
                client._tu_response_future = response_future
                client._tu_response_channel_id = getattr(cmd_channel, 'id', None)
                client._tu_request_started_at = request_started_at
                manual_tu_content = take_manual_tu_snapshot(consume=True)
                if manual_tu_content:
                    response_future.set_result(manual_tu_content)
                    BotLogger.log("Using your $tu instead of sending another.", preset_name, "INFO", client)
                try:
                    for attempt in range(2):
                        if response_future.done():
                            tu_content = response_future.result()
                            break
                        if tu_power_revision is None:
                            # Include changes arriving while the send awaits
                            # Discord's acknowledgement, not just after it.
                            tu_power_revision = client.dk_power_revision
                        if not await send_tu_command(cmd_channel):
                            # A delayed reply can arrive while the retry waits
                            # for channel inactivity or its global pacing slot.
                            if response_future.done():
                                tu_content = response_future.result()
                                break
                            if getattr(client, "_tu_skipped_stale", False):
                                client._tu_skipped_stale = False
                                return
                            backoff = record_tu_failure(client)
                            BotLogger.log(
                                f"Failed to send $tu. Retrying in {backoff:.0f}s.",
                                preset_name,
                                "ERROR",
                            )
                            return
                        client.tu_query_count += 1
                        timeout = 5.5 if attempt == 0 else 8.0
                        try:
                            tu_content = await asyncio.wait_for(asyncio.shield(response_future), timeout=timeout)
                        except asyncio.TimeoutError:
                            async for msg in cmd_channel.history(limit=15):
                                created_at = getattr(msg, 'created_at', None)
                                if created_at is not None and created_at < request_started_at - datetime.timedelta(seconds=1):
                                    continue
                                if is_tu_response_for_self(msg):
                                    tu_content = msg.content
                                    break
                        if tu_content:
                            break
                        if attempt == 0 and not await active_delay(2.0):
                            record_tu_failure(client)
                            return
                finally:
                    client._forced_tu_requested = False
                    if client._tu_response_future is response_future:
                        client._tu_response_future = None
                        client._tu_response_channel_id = None
                        client._tu_request_started_at = None
                    if not response_future.done():
                        response_future.cancel()

                if not tu_content:
                    backoff = record_tu_failure(client)
                    BotLogger.log(f"Failed to get $tu response. Retrying in {backoff:.0f}s (2-command limit).", preset_name, "ERROR")
                    return

                record_tu_success(client)
                # Reset skip reason cache after successful physical $tu
                client._last_tu_skip_reason_key = None
                c_lower = tu_content.lower()
                try:
                    note_tu_totals(tu_content)
                except Exception as error:
                    detail = str(error).encode("ascii", "backslashreplace").decode("ascii")
                    BotLogger.log(f"Totals parse error: {detail}", preset_name, "WARN")

            sphere_budget_observed = client.sphere_button_budget.observe(tu_content, request_started_at)
            if sphere_budget_observed:
                client._sphere_quota_recheck_requested = False
                BotLogger.log(
                    f"Sphere buttons: {client.sphere_button_budget.clicked}/{client.sphere_button_budget.limit} clicked (confirmed by $tu).",
                    preset_name, "INFO",
                )

            # Validate $tu response categories and log warnings if essential sections are missing
            explicit_claim_cooldown = parse_claim_denied_cooldown(c_lower)
            if not ((
                        explicit_claim_cooldown is None
                        and re.search(REGEX_PATTERNS["CLAIM_READY"], c_lower)
                    ) or
                    re.search(REGEX_PATTERNS["CLAIM_RESET"], c_lower) or
                    explicit_claim_cooldown is not None or
                    re.search(REGEX_PATTERNS["CLAIM_COOLDOWN"], c_lower)):
                BotLogger.log("Your $tu response is missing the 'claim' category. Run '$tuarrange' in Discord to include it.", preset_name, "WARN")

            if not re.search(REGEX_PATTERNS["ROLLS_COUNT"], c_lower, re.DOTALL):
                BotLogger.log("Your $tu response is missing the 'rolls' or 'rollsreset' category. Run '$tuarrange' in Discord to include it.", preset_name, "WARN")

            v_rt_ready = any(x in c_lower for x in ["$rt is available", "$rt está pronto", "$rt esta pronto", "$rt está disponível", "$rt está disponible", "$rt est disponible", "$rt est prêt", "$rt is ready"])
            v_rt_reset = parse_timer_minutes("RT_RESET", c_lower)
            v_rt_present = bool(v_rt_ready or v_rt_reset is not None or "$rt" in c_lower or re.search(r'\brt\b', c_lower))
            missing_tu_categories = getattr(client, "_tu_missing_categories", set())
            missing_tu_category_warnings = getattr(client, "_tu_missing_category_warnings", set())
            if v_rt_present:
                missing_tu_categories.discard("rt")
                missing_tu_category_warnings.discard("rt")
            else:
                missing_tu_categories.add("rt")
                if "rt" not in missing_tu_category_warnings:
                    BotLogger.log("Your $tu response has no $rt line. If you have $rt unlocked, run '$tuarrange' in Discord to include it. RT automation will stay disabled until it appears.", preset_name, "WARN")
                    missing_tu_category_warnings.add("rt")
                # Repeating the same $tu query cannot make an unconfigured
                # optional category authoritative; clear stale RT dirtiness.
                clear_status_dirty(client, {"rt"})

            if not (re.search(REGEX_PATTERNS["DK_POWER"], c_lower) or
                    re.search(REGEX_PATTERNS["DK_CONSUMPTION"], c_lower)):
                BotLogger.log("Your $tu response is missing the 'kakerapower' or 'kakerainfo' category. Run '$tuarrange' in Discord to include it.", preset_name, "WARN")

            if not ("$dk" in c_lower or
                    re.search(REGEX_PATTERNS["DK_STOCK"], c_lower) or
                    re.search(REGEX_PATTERNS["DK_READY"], c_lower) or
                    re.search(REGEX_PATTERNS["DK_COOLDOWN"], c_lower)):
                BotLogger.log("Your $tu response is missing the 'dk' category. Run '$tuarrange' in Discord to include it.", preset_name, "WARN")

            # Auto $p reads its timer from $tu, so without the line it never fires.
            if client.auto_p_enabled and "$p" not in c_lower:
                if "p" not in missing_tu_category_warnings:
                    BotLogger.log("Your $tu response has no $p line, so Auto $p cannot tell when $p is ready. Run '$tuarrange' in Discord to include it.", preset_name, "WARN")
                    missing_tu_category_warnings.add("p")
            else:
                missing_tu_category_warnings.discard("p")

            power_snapshot_is_authoritative = False
            try:
                power_match = re.search(REGEX_PATTERNS["DK_POWER"], c_lower)
                if power_match:
                    power_snapshot_is_authoritative = (
                        tu_power_revision is not None
                        and tu_power_revision == client.dk_power_revision
                        and (
                            not client.kakera_power_ledger.has_pending
                            or tu_may_reconcile_pending_power
                        )
                    )
                    if power_snapshot_is_authoritative:
                        client.current_dk_power = int(power_match.group(1))
                        client.kakera_power_ledger.clear()
                        cancel_external_kakera_power_reconcile()
                        client.last_dk_power_update_utc = datetime.datetime.now(timezone.utc)
                    else:
                        request_status_refresh(
                            {"power"},
                            reason="power-changed-during-tu",
                        )
                        BotLogger.log(
                            "Ignoring $tu power for automatic DK: a paid Kakera click is still awaiting its result "
                            "or power changed while the query was in flight.",
                            preset_name,
                            "DEBUG",
                            client,
                        )
                consumption_match = re.search(REGEX_PATTERNS["DK_CONSUMPTION"], c_lower)
                if consumption_match:
                    client.dk_consumption = int(consumption_match.group(1))
                    missing_tu_category_warnings.discard("kakerainfo")
                elif power_match and "kakerainfo" not in missing_tu_category_warnings:
                    missing_tu_category_warnings.add("kakerainfo")
                    BotLogger.log(
                        f"Your $tu response does not say how much power a kakera reaction consumes, so "
                        f"{client.dk_consumption}% is assumed. Run '$tuarrange' in Discord to include 'kakerainfo'.",
                        preset_name, "WARN",
                    )
                dk_stock_match = re.search(REGEX_PATTERNS["DK_STOCK"], c_lower)
                if dk_stock_match: client.dk_stock_count = int(dk_stock_match.group(1))
                elif re.search(REGEX_PATTERNS["DK_READY"], c_lower): client.dk_stock_count = 1
                else: client.dk_stock_count = 0
            except Exception as e:
                BotLogger.log(f"Error parsing Power/DK state: {e}", preset_name, "WARN")

            if (client.auto_dk_enabled and client.dk_power_management and client.rolling_enabled
                    and power_snapshot_is_authoritative
                    and (action_owner.state != "executing" or client._pre_roll_status_required)):
                await handle_dk_power_management(client, cmd_channel, tu_content)

            if client.rolling_enabled and (action_owner.state != "executing" or client._pre_roll_status_required):
                if any(x in c_lower for x in [
                    "$daily is available",
                    "$daily está disponível",
                    "$daily está pronto",
                    "$daily esta pronto",
                    "$daily está disponible",
                    "$daily est disponible",
                ]):
                    BotLogger.log("$daily is available! Sending command...", preset_name, "INFO")
                    if not await guarded_send(cmd_channel, f"{client.mudae_prefix}daily"):
                        return
                    if not await active_delay(2.0 + random.uniform(0.1, 0.5)):
                        return

                if client.auto_dk_enabled:
                    if client.dk_stock_count > 0:
                        schedule_value = getattr(client, "dk_schedule_time", "")
                        scheduled_window = None
                        # Smart Power Refill spends $dk on low power; a
                        # schedule still uses whatever is left at its minute.
                        eligible = not client.dk_power_management
                        if schedule_value:
                            schedule = parse_dk_schedule_time(schedule_value)
                            if schedule is None:
                                BotLogger.log("Invalid Auto $dk schedule; expected HH:MM local times separated by commas.", preset_name, "WARN")
                                eligible = False
                            else:
                                local_now = datetime.datetime.now().astimezone()
                                scheduled_window = scheduled_dk_window_if_due(
                                    schedule, local_now,
                                    getattr(client, "_last_scheduled_dk_window", None),
                                )
                                eligible = scheduled_window is not None
                                schedule_dk_schedule_refresh(schedule, local_now)
                        elif eligible:
                            # Without a schedule, keep the $dk while the power
                            # still pays for a reaction; Mudae itself only asks
                            # for confirmation in that case.
                            current_power = get_current_dk_power()
                            eligible = current_power is None or current_power < client.dk_consumption
                        if eligible:
                            BotLogger.log("$dk is ready! Sending command...", preset_name, "INFO")
                            dk_message = await guarded_send(cmd_channel, f"{client.mudae_prefix}dk")
                            if not dk_message:
                                return
                            dk_answer, reported_power = await dk_reply(dk_message, cmd_channel)
                            BotLogger.log(
                                action_summary(f"{client.mudae_prefix}dk", getattr(client, "_dk_last_reply", ""), dk_answer),
                                preset_name, "INFO")
                            if dk_answer == "prompt" and scheduled_window is not None:
                                # A scheduled $dk is wanted now whatever the power is.
                                if not await guarded_send(cmd_channel, "y"):
                                    return
                                dk_answer = "accepted"
                            elif dk_answer == "prompt":
                                # The power still covers a reaction: keep the $dk.
                                if not await guarded_send(cmd_channel, "n"):
                                    return
                                BotLogger.log("Mudae says the power still covers a reaction; keeping the $dk.", preset_name, "INFO")
                                if reported_power is not None:
                                    client.current_dk_power = reported_power
                                    client.kakera_power_ledger.clear()
                                    mark_dk_power_changed()
                                    client.last_dk_power_update_utc = datetime.datetime.now(timezone.utc)
                            if dk_answer == "accepted":
                                client.dk_stock_count = max(0, client.dk_stock_count - 1)
                                client.current_dk_power = client.max_dk_power
                                client.kakera_power_ledger.clear()
                                mark_dk_power_changed()
                                client.last_dk_power_update_utc = datetime.datetime.now(timezone.utc)
                                client.kakera_react_available = True
                                client.kakera_react_cooldown_until_utc = None
                                if scheduled_window is not None:
                                    client._last_scheduled_dk_window = scheduled_window
                            else:
                                BotLogger.log("Mudae refused $dk; it is tried again on the next status check.", preset_name, "WARN")
                            if not await active_delay(2.0 + random.uniform(0.1, 0.5)):
                                return

                if client.auto_p_enabled:
                    p_on_cooldown = client.next_p_claim_at_utc and now_utc < client.next_p_claim_at_utc
                    if not p_on_cooldown:
                        p_ready = any(x in c_lower for x in [
                            "$p is available", "$p is ready",
                            "$p está disponível", "$p está pronto", "$p esta pronto",
                            "$p está disponible", "$p est disponible",
                        ])
                        p_cooldown_mins = parse_timer_minutes("P_COOLDOWN", c_lower)
                        if p_cooldown_mins is not None:
                            client.p_available = False
                            client.next_p_claim_at_utc = (now_utc + datetime.timedelta(minutes=p_cooldown_mins)).replace(second=0, microsecond=0)
                            schedule_points_refresh(client.next_p_claim_at_utc)
                            BotLogger.log(f"Pokemon ($p): Cooldown ({int(p_cooldown_mins/60)}h {p_cooldown_mins%60}m)", preset_name, "INFO")
                        elif p_ready:
                            client.p_available = True
                            client.next_p_claim_at_utc = None
                            BotLogger.log("Pokemon ($p): Ready", preset_name, "INFO")

                        if client.p_available:
                            BotLogger.log("$p is available! Sending command...", preset_name, "INFO")
                            if not await guarded_send(cmd_channel, f"{client.mudae_prefix}p"):
                                return
                            client.p_available = False
                            client.next_p_claim_at_utc = (datetime.datetime.now(timezone.utc) + datetime.timedelta(hours=2)).replace(second=0, microsecond=0)
                            schedule_points_refresh(client.next_p_claim_at_utc)
                            if not await active_delay(2.0 + random.uniform(0.1, 0.5)):
                                return

            rt_ready = any(x in c_lower for x in ["$rt is available", "$rt está pronto", "$rt esta pronto", "$rt está disponível", "$rt está disponible", "$rt est disponible", "$rt est prêt", "$rt is ready"])
            sphere_status = parse_sphere_game_status(tu_content)
            if sphere_status is not None:
                if any_sphere_game_enabled(client):
                    BotLogger.log(
                        "Sphere games: "
                        + ", ".join(
                            f"${kind} {sphere_status.available_for(kind)}"
                            + (f" ({sphere_status.count_for(kind)} daily + {sphere_status.stored_for(kind)} stored)"
                               if sphere_status.stored_for(kind) else "")
                            for kind in SPHERE_GAME_KINDS
                        )
                        + (f", refill in {sphere_status.refill_minutes}m." if sphere_status.refill_minutes is not None else "."),
                        preset_name,
                        "INFO",
                    )
                client._perk10_sphere_status_seen = True
                await client.sphere_runtime.run_available_sphere_games(cmd_channel, sphere_status)
                schedule_perk10("$tu")
                schedule_auto_give("$tu")
            elif any_sphere_game_enabled(client):
                BotLogger.log(
                    "Auto sphere games are enabled but sphere-game stocks are missing from $tu.",
                    preset_name,
                    "WARN",
                )

            rt_reset_minutes = parse_timer_minutes("RT_RESET", c_lower)
            if rt_reset_minutes is not None:
                client.rt_available = False
                client.rt_available_at_utc = cooldown_deadline(now_utc, rt_reset_minutes)
                BotLogger.log(f"RT: Cooldown ({int(rt_reset_minutes/60)}h {rt_reset_minutes%60}m)", preset_name, "INFO")
            elif rt_ready:
                client.rt_available = True
                client.rt_available_at_utc = None
                BotLogger.log("RT: Ready", preset_name, "INFO")
            else:
                client.rt_available = False
                client.rt_available_at_utc = None
            wait_time = 0
            can_claim = False
            claim_ready = bool(
                explicit_claim_cooldown is None
                and re.search(REGEX_PATTERNS["CLAIM_READY"], c_lower)
            )

            claim_reset_minutes = None
            m_reset = re.search(REGEX_PATTERNS["CLAIM_RESET"], c_lower)
            if m_reset and not any(kw in m_reset.group(0) for kw in ["$daily", "$dk", "$rt"]):
                h_c, m_c = parse_hm(m_reset)
                claim_reset_minutes = h_c * 60 + m_c
            else:
                claim_reset_minutes = explicit_claim_cooldown
                if claim_reset_minutes is None:
                    claim_reset_minutes = parse_timer_minutes("CLAIM_COOLDOWN", c_lower)

            if claim_reset_minutes is not None:
                wait_time = claim_reset_minutes

            if claim_ready:
                client.claim_right_available = True
                client.claim_cooldown_until_utc = None
                client._claim_reset_refresh_requested = False
                BotLogger.log("Claim: Ready", preset_name, "INFO")
                client.current_min_kakera_for_roll_claim = client.min_kakera
                if client.snipe_ignore_min_kakera_reset and claim_reset_minutes is not None and claim_reset_minutes <= 60:
                    client.current_min_kakera_for_roll_claim = 0
                    BotLogger.log(f"Reset soon ({claim_reset_minutes}m). Ignoring Min Kakera.", preset_name, "WARN")
                client.next_claim_reset_at_utc = cooldown_deadline(now_utc, claim_reset_minutes) if claim_reset_minutes is not None else None
                if client.next_claim_reset_at_utc is not None:
                    changed, refined = client.claim_reset_anchor.observe(
                        client.next_claim_reset_at_utc, now_utc,
                    )
                    client.next_claim_reset_at_utc = client.claim_reset_anchor.next_boundary_at_utc
                    client.current_claim_cycle_id = client.claim_reset_anchor.cycle_id_for_boundary(
                        client.claim_reset_anchor.next_boundary_index - 1,
                    )
                    if changed or refined:
                        BotLogger.log("Reset anchor refined by authoritative /tu (claim).", preset_name, "DEBUG", client)
                can_claim = True
                await resolve_pending_claim_from_status(claim_available=True, channel=channel)
                if getattr(client, '_claim_reset_rolls_pending', False) and client.collected_rolls:
                    deferred_rolls = list(client.collected_rolls)
                    client.collected_rolls.clear()
                    client._claim_reset_rolls_pending = False
                    BotLogger.log(
                        f"Processing {len(deferred_rolls)} roll(s) saved at the claim reset boundary.",
                        preset_name,
                        "CLAIM",
                    )
                    await handle_mudae_messages(
                        client,
                        channel,
                        deferred_rolls,
                        client.current_min_kakera_for_roll_claim == 0,
                        client.key_mode and not client.rt_available and not client.claim_right_available,
                    )
            elif claim_reset_minutes is not None:
                client.current_min_kakera_for_roll_claim = client.min_kakera
                BotLogger.log(f"Claim: Cooldown ({int(claim_reset_minutes/60)}h {claim_reset_minutes%60}m)", preset_name, "INFO")
                set_claim_cooldown(claim_reset_minutes, source="self-$tu")
                changed, refined = client.claim_reset_anchor.observe(
                    client.next_claim_reset_at_utc, now_utc,
                )
                client.next_claim_reset_at_utc = client.claim_reset_anchor.next_boundary_at_utc
                client.current_claim_cycle_id = client.claim_reset_anchor.cycle_id_for_boundary(
                    client.claim_reset_anchor.next_boundary_index - 1,
                )
                if changed or refined:
                    BotLogger.log("Reset anchor refined by authoritative /tu (claim).", preset_name, "DEBUG", client)
                await resolve_pending_claim_from_status(claim_available=False, channel=channel)
            else:
                wait_g = parse_timer_minutes("GENERIC_COOLDOWN", c_lower.split('\n')[0])
                if wait_g is not None:
                    wait_time = wait_g
                    claim_reset_minutes = wait_time
                    BotLogger.log(f"Claim: Cooldown ({int(wait_time/60)}h {wait_time%60}m) (Generic)", preset_name, "INFO")
                    set_claim_cooldown(wait_time, source="self-$tu-generic-timer")
                    await resolve_pending_claim_from_status(claim_available=False, channel=channel)
                else:
                    can_claim = client.claim_right_available
                    BotLogger.log("Claim state was not present in $tu; keeping the last verified state.", preset_name, "WARN")
                    await resolve_pending_claim_from_status(claim_available=None, channel=channel)

            if client.pending_claim:
                mark_status_dirty(client, {"claim"}, reason="pending-claim-unresolved", urgent=True)
                defer_tu_queries(client, 45.0)
                return

            parsed_rolls = None
            roll_reset_minutes = None
            roll_anchor_materially_reanchored = False
            now_utc = datetime.datetime.now(timezone.utc)
            rolls_match = re.search(REGEX_PATTERNS["ROLLS_COUNT"], c_lower, re.DOTALL)
            if rolls_match:
                try:
                    parsed_rolls = int(re.sub(r"[^\d]", "", rolls_match.group(1)))
                except Exception:
                    parsed_rolls = None
                roll_reset_minutes = parse_timer_minutes("ROLL_RESET_TU", c_lower[rolls_match.end():])
            if roll_reset_minutes is None:
                roll_reset_minutes = parse_timer_minutes("ROLL_RESET", c_lower)
            if roll_reset_minutes is not None:
                # This account's complete $tu is authoritative. Keep the
                # parsed boundary if the narrower roll-count parser misses
                # the same localized reset phrase below.
                proposed_reset = cooldown_deadline(now_utc, roll_reset_minutes)
                if parsed_rolls is None:
                    proposed_reset, _ = reconcile_roll_reset_deadline(
                        client.roll_reset_at_utc, now_utc, proposed_reset,
                    )
                changed, refined = client.roll_reset_anchor.observe(
                    proposed_reset, now_utc,
                    private_roll_count=(parsed_rolls is not None),
                )
                roll_anchor_materially_reanchored = changed
                client.roll_reset_at_utc = client.roll_reset_anchor.next_boundary_at_utc
                client.current_roll_cycle_id = client.roll_reset_anchor.cycle_id_for_boundary(
                    client.roll_reset_anchor.next_boundary_index - 1,
                )
                if changed or refined:
                    BotLogger.log("Reset anchor refined by authoritative /tu (roll).", preset_name, "DEBUG", client)

            if parsed_rolls is not None:
                reconcile_authoritative_current_roll_count(
                    parsed_rolls,
                    observation_kind="check-status",
                    observed_at_utc=now_utc,
                    material_reanchor=roll_anchor_materially_reanchored,
                )

            reaction_text = c_lower.replace("*", "").replace("_", "")
            if any(x in reaction_text for x in ["can't react", "cannot react", "não pode reagir", "no puedes reaccionar", "ne pouvez pas réagir"]):
                client.kakera_react_available = False
                k_cooldown = parse_timer_minutes("KAKERA_COOLDOWN", reaction_text)
                client.kakera_react_cooldown_until_utc = kakera_cooldown_deadline(now_utc, k_cooldown)
            elif any(x in reaction_text for x in ["you can react", "pode reagir", "pegar kakera", "puedes reaccionar", "pouvez réagir"]):
                client.kakera_react_available = True
                client.kakera_react_cooldown_until_utc = None

            fresh_fields = set()
            if claim_ready or claim_reset_minutes is not None:
                fresh_fields.add("claim")
            if re.search(REGEX_PATTERNS["ROLLS_COUNT"], c_lower, re.DOTALL) and roll_reset_minutes is not None:
                fresh_fields.add("rolls")
            if rt_ready or rt_reset_minutes is not None:
                fresh_fields.add("rt")
            if power_match and power_snapshot_is_authoritative:
                fresh_fields.add("power")
            if dk_stock_match or re.search(REGEX_PATTERNS["DK_READY"], c_lower) or re.search(REGEX_PATTERNS["DK_COOLDOWN"], c_lower):
                fresh_fields.add("dk")
            if sphere_budget_observed or (
                not client._sphere_quota_recheck_requested
                and ("$p" in c_lower or "$daily" in c_lower)
            ):
                fresh_fields.add("points")
            clear_status_dirty(client, fresh_fields)
            if "rolls" not in fresh_fields:
                # A response without a usable Rolls snapshot did not fulfill
                # the active count-reconciliation attempt. The normal partial
                # response defer below remains the retry throttle.
                release_roll_count_reconciliation(client)
            required_fields = {"claim", "rolls"} if proceed_to_rolls or client._pre_roll_status_required else {"claim"}
            if "rt" not in getattr(client, "_tu_missing_categories", set()):
                required_fields.add("rt")
            core_complete = required_fields.issubset(fresh_fields)
            client.last_tu_snapshot_complete = core_complete
            client.last_tu_query_utc = datetime.datetime.now(timezone.utc) if core_complete else None
            if not core_complete:
                mark_status_dirty(client, required_fields - fresh_fields, reason="partial-tu-response")
                defer_tu_queries(client, 30.0)
                consume_current_tu_urgency_for_backoff(client)
            else:
                client._tu_timing_deadline_utc = None
                if not any(r == "power-changed-during-tu" for r in status_refresh_reasons(client)):
                    clear_status_dirty(client)
                else:
                    client._status_refresh_reasons.discard("mudae-maintenance")
                    client._status_refresh_reasons.discard("discord-reconnect")
                schedule_periodic_sanity_sync(now_utc)
                client._pre_roll_status_cycle_id = client.current_roll_cycle_id
                client._pre_roll_status_requested_at = client._tu_last_sent_at_utc or request_started_at
                if (
                    "rolls" in fresh_fields
                    and action_owner.state == "executing"
                    and action_owner.cycle_id != client.current_roll_cycle_id
                    and action_owner.cycle_id in {
                        client._auto_rolls_ack_ambiguous_cycle_id,
                        client._auto_rolls_reconcile_cycle_id,
                    }
                    and not normal_roll_action_state_is_dirty(client, client.current_roll_cycle_id)
                ):
                    # The item response belongs to the newly observed cycle.
                    # Release the old transaction instead of polling forever
                    # for a snapshot of a cycle that has already expired.
                    old_cycle_id = action_owner.cycle_id
                    if client.rolls_used_cycle_id == old_cycle_id:
                        client.rolls_used_cycle_id = client.current_roll_cycle_id
                    client._auto_rolls_ack_ambiguous_cycle_id = None
                    client._auto_rolls_reconcile_cycle_id = None
                    client._rolls_ack_retry_after = 0.0
                    client._normal_roll_transaction_cycle_id = None
                    client._preserve_collected_rolls = True
                    action_owner.schedule(
                        cycle_id=client.current_roll_cycle_id, now_utc=now_utc,
                    )
                    await complete_owned_normal_roll_transaction(old_cycle_id, channel)
            if client.key_limit_hit:
                return
            # Decide the Lurker window before the early returns below, so a
            # roll batch that is already scheduled cannot skip the hold or the dump.
            is_timing_window = bool(client.time_rolls_to_claim_reset and claim_reset_minutes is not None and claim_reset_minutes <= 60)
            is_panic_window, is_lurking = lurker_window_state(
                lurker_mode=client.lurker_mode,
                final_round_only=getattr(client, "lurker_final_round_only", False),
                claim_available=client.claim_right_available,
                claim_reset_minutes=claim_reset_minutes,
                panic_roll_minutes=panic_lead_minutes(),
                round_minutes=client.roll_interval,
            )
            if is_panic_window:
                client.current_min_kakera_for_roll_claim = 0
                BotLogger.log(f"Panic Roll Mode: Reset soon ({claim_reset_minutes}m). Dumping everything.", preset_name, "CLAIM")
            elif is_lurking:
                BotLogger.log(f"Lurking Mode: Waiting. Panic in {claim_reset_minutes - panic_lead_minutes()}m.", preset_name, "INFO")
            elif client.lurker_mode and client.claim_right_available and claim_reset_minutes is not None:
                BotLogger.log(f"Lurking Mode: Rolling normally until the last round ({claim_reset_minutes - client.roll_interval}m).", preset_name, "INFO")
            if client._pre_roll_status_required:
                # The requesting owner resumes only after all status commands
                # and parsing finish; do not schedule a competing roll callback.
                mk_match = re.search(REGEX_PATTERNS["MK_BONUS"], c_lower)
                client.mk_rolls_left = int(re.sub(r"[^\d]", "", mk_match.group(1))) if mk_match else 0
                return
            if (
                client.predicted_roll_state_valid
                and client.predicted_roll_cycle_id == client.current_roll_cycle_id
                and client.normal_roll_action_owner.is_pending(client.current_roll_cycle_id)
                and not status_dirty_fields(client)
                and not is_lurking
            ):
                # The query has paid its timing delay. Wake the same owner
                # now, replacing any outstanding status-retry callback.
                scheduled_trigger = bool(client.scheduled_roll_due and client.rolling_enabled and proceed_to_rolls)
                schedule_owned_normal_roll_action(
                    client.current_roll_cycle_id, now_utc,
                    scheduled_trigger=scheduled_trigger, status_refreshed=True,
                )
                if scheduled_trigger:
                    client.scheduled_roll_due = False
                return

            mk_match = re.search(REGEX_PATTERNS["MK_BONUS"], c_lower)
            client.mk_rolls_left = int(re.sub(r"[^\d]", "", mk_match.group(1))) if mk_match else 0

            pending_rolls, pending_us, pending_mk = pending_roll_work(proceed_to_rolls)
            immediate_roll, should_evaluate_roll_state = normal_roll_behavior_flags(
                rolling_enabled=client.rolling_enabled,
                proceed_to_rolls=proceed_to_rolls,
                scheduled_roll_due=client.scheduled_roll_due,
                can_claim=can_claim,
                is_lurking=is_lurking,
                key_mode=client.key_mode,
                rt_available=client.rt_available,
                is_timing_window=is_timing_window,
                is_panic_window=is_panic_window,
                pending_rolls=pending_rolls,
                pending_us=pending_us,
                claim_reset_minutes=claim_reset_minutes,
                roll_reset_minutes=roll_reset_minutes,
                # "Main keeps rolling while an alt can claim" (read only when the main's own state says no).
                alt_can_claim=bool(not (can_claim or client.key_mode or client.rt_available) and alt_claim_counts()),
            )

            if (
                client.rolling_enabled and proceed_to_rolls and not immediate_roll
                and action_owner.state != "executing"
            ):
                if pending_mk:
                    await process_mk_rolls(client, channel, scheduler_cycle_id)
                    if not await active_delay(2): return
                    return

            if should_evaluate_roll_state:
                scheduled_trigger = client.scheduled_roll_due
                client.scheduled_roll_due = False
                if scheduled_trigger:
                    BotLogger.log("Scheduled trigger is forcing an available-roll check.", preset_name, "RESET")
                await check_rolls_left_tu(client, channel, mudae_prefix, log_function, preset_name,
                                          tu_content, (client.current_min_kakera_for_roll_claim == 0),
                                          (client.key_mode and not client.rt_available and not client.claim_right_available),
                                          scheduler_cycle_id, scheduled_trigger=scheduled_trigger)
            elif client.rolling_enabled and proceed_to_rolls:
                sleep_choices = []
                is_timing_waiting = bool(
                    client.time_rolls_to_claim_reset
                    and not client.claim_right_available
                    and claim_reset_minutes is not None
                    and claim_reset_minutes > 60
                )
                if is_timing_waiting:
                    sleep_choices.append((float(claim_reset_minutes - 60), "timing threshold arrival", True, {"rolls"}))
                else:
                    if wait_time > 0: sleep_choices.append((float(wait_time), "claim cooldown", True, {"claim"}))
                    if is_lurking and claim_reset_minutes is not None:
                        sleep_choices.append((float(claim_reset_minutes - panic_lead_minutes()), "panic roll window arrival", True, {"claim", "rolls"}))
                    if rt_reset_minutes is not None and rt_reset_minutes > 0:
                        sleep_choices.append((float(rt_reset_minutes), "$rt reset", True, {"rt"}))
                    if roll_reset_minutes is not None and roll_reset_minutes > 0:
                        sleep_choices.append((float(roll_reset_minutes), "rolls replenishment", True, {"rolls"}))

                if sleep_choices:
                    sleep_choices.sort(key=lambda x: x[0])
                    await humanized_wait_and_proceed(client, channel, max(0.05, sleep_choices[0][0]), sleep_choices[0][1], hard_deadline=sleep_choices[0][2], boundary_fields=sleep_choices[0][3])
                else:
                    await humanized_wait_and_proceed(client, channel, 30, "default status cycle")
        except asyncio.CancelledError:
            release_roll_count_reconciliation(client)
            raise
        except Exception:
            if release_roll_count_reconciliation(client):
                record_tu_failure(client)
            raise
        finally:
            client.is_processing_cycle = False
            if (getattr(client, "_deferred_independent_known_work", False)
                    and not getattr(client, "_runtime_stopping", False)
                    and not _mobile_runtime_stop_event.is_set()):
                client.loop.create_task(drain_deferred_independent_work(channel))

    async def send_auto_us(amount, fallback_channel):
        if client._us_lock is None:
            client._us_lock = asyncio.Lock()
        async with client._us_lock:
            if client._us_in_flight or client.key_limit_hit:
                return False
            cmd_channel = _get_command_channel() or fallback_channel
            chunks = [amount]
            if client.bulk_us_enabled and amount > 20:
                chunks = [20] * (amount // 20) + ([amount % 20] if amount % 20 else [])
            sent = 0
            all_acknowledged = True
            for chunk in chunks:
                if client.key_limit_hit:
                    break
                command = f"{client.mudae_prefix}us {chunk}"
                message = await guarded_send(cmd_channel, command)
                if not message:
                    if sent == 0:
                        client._us_retry_after = time.monotonic() + 30
                        return False
                    all_acknowledged = False
                    break
                sent += chunk
                # Mudae answers `$us N` with a ✅ when it used exactly N stacked
                # rolls, and with a text when it used none.
                message_id = getattr(message, "id", None)
                if message_id is None or not await await_mudae_command_ack(message_id, command):
                    all_acknowledged = False
                if len(chunks) > 1 and sent < amount:
                    if not await active_delay(random.uniform(1.5, 2.5)):
                        break
            if sent == 0:
                return False
            if all_acknowledged:
                # The ✅ already settled the count; another $tu would only repeat it.
                client.us_pulled_this_cycle += sent
                client.rolls_left += sent
                client._local_extra_rolls_pending += sent
                BotLogger.log(
                    f"Auto $us: Mudae confirmed {sent} saved roll(s); rolling them without another $tu.",
                    preset_name, "INFO",
                )
                wake_status_loop()
                return True
            client._us_in_flight = True
            client._us_pending_amount = sent
            mode = " in bulk mode" if len(chunks) > 1 else ""
            BotLogger.log(f"Auto $us: requested {sent} saved roll(s){mode}; awaiting $tu confirmation.", preset_name, "INFO")
            await active_delay(1.5)
            request_status_refresh({"rolls"}, reason="auto-us-sent", urgent=True)
            return True

    async def check_rolls_left_tu(client, channel, mudae_prefix, log_function, preset_name,
                                  tu_message_content_for_rolls, ignore_limit_for_post_roll, key_mode_only_kakera_for_post_roll, scheduler_cycle_id,
                                  scheduled_trigger=False):
        content_lower = tu_message_content_for_rolls.lower()
        rolls_left = us_rolls_left = reset_time_r = 0
        now_utc = datetime.datetime.now(timezone.utc)

        main_match = re.search(REGEX_PATTERNS["ROLLS_COUNT"], content_lower, re.DOTALL)
        if main_match:
            rolls_left = int(re.sub(r"[^\d]", "", main_match.group(1)))
            for bonus_match in re.finditer(REGEX_PATTERNS["BONUS_ROLLS"], main_match.group(2)):
                amt = int(re.sub(r"[^\d]", "", bonus_match.group(1)))
                if bonus_match.group(2).lower() == "us": us_rolls_left += amt
                else: client.mk_rolls_left = amt

            reported_reset_time_r = parse_timer_minutes("ROLL_RESET_TU", content_lower[main_match.end():])
            known_roll_deadline = getattr(client, 'roll_reset_at_utc', None)
            reset_time_r = roll_reset_wait_minutes(
                reported_reset_time_r,
                known_roll_deadline,
                now_utc,
            )
            if reported_reset_time_r is not None:
                new_reset = (now_utc + datetime.timedelta(minutes=reset_time_r)).replace(second=0, microsecond=0)
                reconciled_reset, boundary_advanced = reconcile_roll_reset_deadline(
                    known_roll_deadline,
                    now_utc,
                    new_reset,
                )
                if boundary_advanced:
                    client.us_pulled_this_cycle = 0
                    client.us_failed_this_cycle = False
                client.roll_reset_at_utc = reconciled_reset
            elif known_roll_deadline is None or known_roll_deadline <= now_utc:
                client.roll_reset_at_utc, _ = reconcile_roll_reset_deadline(
                    known_roll_deadline,
                    now_utc,
                    (now_utc + datetime.timedelta(minutes=reset_time_r)).replace(second=0, microsecond=0),
                )

            total_rolls = rolls_left + us_rolls_left
            reconcile_authoritative_current_roll_count(
                total_rolls,
                observation_kind="check-rolls-tu",
                observed_at_utc=now_utc,
                base_normal_remaining=rolls_left,
            )
            if client._us_in_flight:
                requested = client._us_pending_amount
                if us_rolls_left > 0:
                    client.us_pulled_this_cycle += min(requested, us_rolls_left)
                    client._us_in_flight = False
                    client._us_pending_amount = 0
                else:
                    # A $tu response can race the saved-roll command and still
                    # report normal rolls, or the command can be rejected while
                    # those rolls remain.  Either way this request is no longer
                    # in flight.  Keeping the flag set here permanently disables
                    # Auto $us until the process is restarted.
                    client._us_in_flight = False
                    client._us_pending_amount = 0
                    client._us_retry_after = (
                        0.0 if total_rolls > 0 else time.monotonic() + 30
                    )
                    if total_rolls > 0:
                        BotLogger.log(
                            "Auto $us was not acknowledged while normal rolls remain; "
                            "it will retry after they finish.",
                            preset_name,
                            "INFO",
                        )

            action_owner = client.normal_roll_action_owner
            if (
                action_owner.state == "executing"
                and action_owner.cycle_id == client.current_roll_cycle_id
                and action_owner.cycle_id in {
                    getattr(client, "_auto_rolls_ack_ambiguous_cycle_id", None),
                    getattr(client, "_auto_rolls_reconcile_cycle_id", None),
                }
            ):
                # Resume through the same callback executor. ``scheduler_cycle_id``
                # is deliberately never used for owner operations.
                schedule_owned_normal_roll_action(action_owner.cycle_id, now_utc)
                return

            if total_rolls == 0:
                if is_inactive_hour():
                    wait_s = seconds_until_active()
                    BotLogger.log("Sleeping until active period (Auto rolls interrupted).", preset_name, "RESET")
                    await _interruptible_sleep(wait_s)
                    return

                rolls_did_execute = False
                if getattr(client, 'auto_rolls_enabled', False):
                    rolls_decision = evaluate_daily_rolls(now_utc)
                    if rolls_decision == "execute":
                        cycle_id = client.current_roll_cycle_id or roll_replenishment_cycle_key(client.roll_reset_at_utc)
                        if cycle_id is None:
                            request_status_refresh({"rolls"}, reason="auto-rolls-cycle-unknown", urgent=True)
                            return
                        # Fresh /tu status and locally predicted operation use
                        # the exact same owner and action callback. There is no
                        # legacy path permitted to launch a direct batch here.
                        BotLogger.log("Auto $rolls: claim ready; scheduling the owned normal action.", preset_name, "INFO")
                        schedule_owned_normal_roll_action(cycle_id, now_utc)
                        return
                    if rolls_decision == "outside-claim-hour":
                        BotLogger.log("Auto $rolls: outside configured claim hour.", preset_name, "DEBUG", client)
                    elif rolls_decision == "already-used":
                        BotLogger.log("Auto $rolls: already used this roll interval.", preset_name, "DEBUG", client)
                    elif rolls_decision == "limit-reached":
                        BotLogger.log("Auto $rolls: limit reached.", preset_name, "DEBUG", client)

                if not rolls_did_execute and pending_roll_work()[1]:
                    remaining = client.auto_us_limit - client.us_pulled_this_cycle if client.auto_us_limit > 0 else 20
                    amount = remaining if client.bulk_us_enabled else min(20, remaining)
                    amount = saved_rolls_that_fit(
                        now_utc, client.roll_reset_at_utc, amount,
                        client.roll_speed, client.use_slash_rolls,
                    )
                    if amount < 1:
                        BotLogger.log("Auto $us: too close to the roll reset; keeping the saved rolls.", preset_name, "INFO")
                    elif await send_auto_us(amount, channel):
                        return

                m_c = re.search(REGEX_PATTERNS["CLAIM_RESET"], content_lower)
                if m_c and any(kw in m_c.group(0) for kw in ["$daily", "$dk", "$rt"]): m_c = None

                c_min = None
                if m_c:
                    h, m = parse_hm(m_c)
                    c_min = h * 60 + m
                else:
                    c_min = parse_claim_denied_cooldown(content_lower)
                    if c_min is None:
                        c_min = parse_timer_minutes("CLAIM_COOLDOWN", content_lower)

                sleep_candidates = []
                is_timing_wait_tu = bool(
                    client.time_rolls_to_claim_reset
                    and not client.claim_right_available
                    and c_min is not None
                    and c_min > 60
                )
                if is_timing_wait_tu:
                    sleep_candidates.append((float(c_min - 60), "timing window arrival", True, {"rolls"}))
                else:
                    sleep_candidates.append((float(reset_time_r or 60), "rolls reset", True, {"rolls"}))
                    if c_min is not None:
                        if not client.claim_right_available:
                            sleep_candidates.append((max(0.05, float(c_min)), "claim reset verification", True, {"claim"}))
                        if client.claim_right_available and c_min > panic_lead_minutes():
                            sleep_candidates.append((float(c_min - panic_lead_minutes()), "panic roll arrival", True, {"claim", "rolls"}))
                sleep_candidates.sort(key=lambda x: x[0])
                await humanized_wait_and_proceed(client, channel, max(0.05, sleep_candidates[0][0]), sleep_candidates[0][1], hard_deadline=sleep_candidates[0][2], boundary_fields=sleep_candidates[0][3])
            else:
                logical_roll_cycle_id = (
                    client.current_roll_cycle_id
                    or roll_replenishment_cycle_key(client.roll_reset_at_utc)
                )
                if logical_roll_cycle_id is None:
                    request_status_refresh({"rolls"}, reason="normal-action-cycle-unknown", urgent=True)
                    return
                if client.current_roll_cycle_id is None:
                    client.current_roll_cycle_id = logical_roll_cycle_id
                BotLogger.log(
                    f"Rolls: {total_rolls}; scheduling the owned normal action"
                    + (" (scheduled trigger)." if scheduled_trigger else "."),
                    preset_name, "INFO",
                )
                schedule_owned_normal_roll_action(
                    logical_roll_cycle_id,
                    now_utc,
                    scheduled_trigger=scheduled_trigger,
                    status_refreshed=True,
                )
                return
        else:
            BotLogger.log("Could not parse roll count.", preset_name, "ERROR")
            await asyncio.sleep(30)

    def clear_pending_mk_roll(operation=None, reason=None):
        pending = getattr(client, "_pending_mk_roll", None)
        if pending is None or (operation is not None and pending is not operation):
            return False
        client._pending_mk_roll = None
        pending.mark_send_failed()
        future = getattr(pending, "future", None)
        if future is not None and not future.done():
            future.set_result(None)
        if reason:
            BotLogger.log(f"Cleared pending $mk correlation ({reason}).", preset_name, "DEBUG", client)
        return True

    def begin_pending_mk_roll(channel):
        clear_pending_mk_roll(reason="superseded")
        client._mk_roll_generation += 1
        operation = PendingMkRollOperation(
            generation=client._mk_roll_generation,
            channel_id=channel.id,
            expected_user_id=client.user.id,
            registered_at_utc=datetime.datetime.now(datetime.timezone.utc),
            future=client.loop.create_future(),
        )
        client._pending_mk_roll = operation
        return operation

    def remember_classified_mk_roll(message_id):
        if message_id is None:
            return
        client._classified_mk_roll_messages[message_id] = time.monotonic()
        while len(client._classified_mk_roll_messages) > 500:
            client._classified_mk_roll_messages.pop(next(iter(client._classified_mk_roll_messages)))

    def observe_roll_command_message(message):
        """Record exact text roll commands before any author/channel filtering."""
        content = getattr(message, "content", None)
        author = getattr(message, "author", None)
        channel = getattr(message, "channel", None)
        if not content or author is None or channel is None:
            return None
        observed_channels = {
            client.target_channel_id,
            *getattr(client, "snipe_channels", []),
            *getattr(client, "kakera_snipe_channels", []),
        }
        if channel.id not in observed_channels:
            return None
        commands = {
            "w", "h", "m", "wx", "mx", "hx", "wa", "ha", "ma",
            "mg", "hg", "wg", "mk", "rolls",
            str(getattr(client, "roll_command", "") or "").strip().lower(),
        }
        commands.discard("")
        command_name = next((
            command for command in commands
            if normalized_mudae_command_matches(
                content, client.mudae_prefix, command
            )
        ), None)
        if command_name is None:
            return None
        message_id = getattr(message, "id", None)
        observed = client.roll_command_correlation.observe_text_command(
            channel_id=channel.id,
            owner_id=author.id,
            owner_name=getattr(author, "name", ""),
            command_name=command_name,
            message_id=message_id,
            sent_at_utc=getattr(message, "created_at", None),
        )
        if author.id == client.user.id and not getattr(observed, "automation_owned", False) and command_name != "mk":
            # A manually sent normal roll/$rolls consumes unknown private
            # state.  Cancel the pending prediction and defer recovery long
            # enough that this does not manufacture a reset-boundary /tu.
            cid = client.current_roll_cycle_id
            if cid is not None:
                state = get_normal_roll_cycle_state(client, cid)
                if state is not None:
                    state.known_consumed += 1
            client.predicted_roll_state_valid = False
            cancelled_owner = client.normal_roll_action_owner.cancel()
            if cancelled_owner:
                client.rolls_left = 0
                handle = getattr(client, "_predicted_roll_action_handle", None)
                if handle is not None and not handle.cancelled():
                    handle.cancel()
                client._predicted_roll_action_handle = None
            else:
                # A real manual command may make the final count uncertain,
                # but it must not truncate the automation-owned batch already
                # executing. Reconcile once that exclusive owner releases it.
                client._roll_batch_deferred_status_fields.add("rolls")
                mark_status_dirty(client, {"rolls"}, reason="manual-roll-during-owned-batch")
            client._manual_roll_sync_at_utc = datetime.datetime.now(timezone.utc) + datetime.timedelta(seconds=20)
            BotLogger.log("Manual roll activity invalidated predicted normal-roll state.", preset_name, "DEBUG", client)
        return observed

    async def process_mk_rolls(client, channel, current_cycle_id):
        if channel.id != client.target_channel_id:
            channel = client.get_channel(client.target_channel_id) or client._main_channel or channel
        if client.is_paused or client.key_limit_hit or not getattr(client, 'auto_mk_enabled', True) or client.mk_rolls_left <= 0: return
        # Ordinary rolls do not spend power; $mk must still wait for its
        # own resource snapshot when a Kakera result is being reconciled.
        if "power" in status_dirty_fields(client):
            return

        current_power = get_current_dk_power()
        if current_power is None:
            request_status_refresh({"power"}, reason="mk-power-unknown", urgent=True)
            return
        if client.auto_mk_full_power_only and current_power < client.max_dk_power:
            wait_signature = (
                int(current_power),
                int(client.max_dk_power),
                int(getattr(client, "dk_power_revision", 0) or 0),
            )
            existing_refresh = getattr(client, "_mk_full_power_refresh_at", None)
            if mk_full_power_wait_is_unchanged(
                existing_refresh,
                getattr(client, "_mk_full_power_wait_signature", None),
                current_power=current_power,
                max_power=client.max_dk_power,
                power_revision=getattr(client, "dk_power_revision", 0),
                now_monotonic=time.monotonic(),
            ):
                return
            missing_power = client.max_dk_power - current_power
            full_power_delay = max(60.0, missing_power * 180.0 + 5.0)
            if client.roll_reset_at_utc:
                reset_delay = (
                    client.roll_reset_at_utc - datetime.datetime.now(timezone.utc)
                ).total_seconds() + 2.0
                full_power_delay = min(full_power_delay, max(60.0, reset_delay))
            refresh_at = time.monotonic() + full_power_delay
            if (
                client._mk_full_power_refresh_at is None
                or client._mk_full_power_refresh_at <= time.monotonic()
                or refresh_at < client._mk_full_power_refresh_at - 30
            ):
                old_handle = getattr(client, "_mk_full_power_refresh_handle", None)
                if old_handle is not None and not old_handle.cancelled():
                    old_handle.cancel()
                client._mk_full_power_refresh_at = refresh_at
                client._mk_full_power_wait_signature = wait_signature

                def wake_for_full_mk_power(expected_signature=wait_signature):
                    if client._mk_full_power_wait_signature != expected_signature:
                        return
                    client._mk_full_power_refresh_at = None
                    client._mk_full_power_refresh_handle = None
                    client._mk_full_power_wait_signature = None
                    request_status_refresh({"power", "rolls"}, "mk-full-power")

                client._mk_full_power_refresh_handle = client.loop.call_later(
                    full_power_delay,
                    wake_for_full_mk_power,
                )
            BotLogger.log(
                f"Skipping $mk until full power ({current_power}%/{client.max_dk_power}%). "
                f"Status refresh scheduled in about {max(1, int(full_power_delay / 60))}m.",
                preset_name,
                "INFO",
            )
            return

        full_power_handle = getattr(client, "_mk_full_power_refresh_handle", None)
        if full_power_handle is not None and not full_power_handle.cancelled():
            full_power_handle.cancel()
        client._mk_full_power_refresh_handle = None
        client._mk_full_power_refresh_at = None
        client._mk_full_power_wait_signature = None

        if get_current_dk_power() >= client.dk_consumption or client.mk_bypass_power_check:
            used = 0
            while (
                client.mk_rolls_left > 0
                and (get_current_dk_power() >= client.dk_consumption or client.mk_bypass_power_check)
                and (not client.auto_mk_full_power_only or get_current_dk_power() >= client.max_dk_power)
            ):
                if client.is_paused or is_maintenance_active() or client.interrupt_rolling:
                    break
                command_label = "/mk" if effective_slash_rolls() and not client.slash_fallback_active else f"{client.mudae_prefix}mk"
                BotLogger.log(f"Using {command_label} ({client.mk_rolls_left} left, Power: {get_current_dk_power()}%)", preset_name, "KAKERA")
                operation = begin_pending_mk_roll(channel)
                response_received = False
                try:
                    if not await send_roll_command(
                        channel, "mk", pending_operation=operation
                    ):
                        break
                    client.mk_rolls_left -= 1
                    used += 1
                    try:
                        response = await asyncio.wait_for(asyncio.shield(operation.future), timeout=45.0)
                        response_received = response is not None
                    except asyncio.TimeoutError:
                        BotLogger.log(
                            "$mk response correlation timed out; no channel-history fallback will be used.",
                            preset_name,
                            "WARN",
                        )
                        request_status_refresh({"rolls", "power"}, reason="mk-response-timeout", urgent=True)
                    except asyncio.CancelledError:
                        raise
                finally:
                    clear_pending_mk_roll(operation, reason="completed" if response_received else "interrupted-or-timeout")
                if not response_received:
                    break
                if not await active_delay(1):
                    break
            if used > 0: BotLogger.log(f"Used {used} MK rolls.", preset_name, "KAKERA")
        else:
            BotLogger.log(f"Skipping $mk: Insufficient power ({get_current_dk_power()}% < {client.dk_consumption}%).", preset_name, "INFO")

    async def execute_farm_forcedivorce(client, channel, char_name, reason):
        """Release the configured farm character and confirm through the shared command queue."""
        if client.is_paused or is_maintenance_active():
            return False
        channel = _get_forcedivorce_channel(channel)
        if channel is None:
            BotLogger.log("Kakera Farm: No channel is available for forcedivorce.", preset_name, "WARN")
            return False
        # Each configured phase is independent. A before-roll cleanup attempt
        # must not suppress the post-claim release of the same character.
        release_key = (
            str(char_name or "").strip().casefold(),
            str(reason or "").strip().casefold(),
        )
        now_monotonic = time.monotonic()
        last_release = client._farm_release_recent.get(release_key, 0.0)
        if release_key and now_monotonic - last_release < 15.0:
            BotLogger.log(f"Kakera Farm: Skipping duplicate forcedivorce for {char_name}.", preset_name, "DEBUG", client)
            return True
        if release_key:
            client._farm_release_recent[release_key] = now_monotonic
        if client._farm_release_lock is None:
            client._farm_release_lock = asyncio.Lock()
        # Mudae accepts only one interactive harem command per account. Keep
        # the command, its confirmation, and the short processing grace period
        # atomic when several edited farm claims arrive almost simultaneously.
        async with client._farm_release_lock:
            for attempt in range(3):
                BotLogger.log(f"Kakera Farm: Forcedivorcing {char_name} {reason}.", preset_name, "INFO")
                if not await guarded_send(channel, f"{client.mudae_prefix}forcedivorce {char_name}"):
                    client._farm_release_recent.pop(release_key, None)
                    BotLogger.log(f"Kakera Farm: Could not send forcedivorce for {char_name}.", preset_name, "WARN")
                    return False
                if not await active_delay(1.5 + random.uniform(0.1, 0.4)):
                    return False

                harem_busy = False
                async for msg in channel.history(limit=5):
                    if msg.author.id == TARGET_BOT_ID and msg.content:
                        c_low = msg.content.lower()
                        if "harem" in c_low and any(phrase in c_low for phrase in ("being processed", "en cours", "procesando", "processando")):
                            harem_busy = True
                            break
                if harem_busy:
                    if attempt < 2:
                        BotLogger.log(f"Kakera Farm: Harem command busy, retrying in 3s (attempt {attempt + 1}/3)...", preset_name, "WARN")
                        if not await active_delay(3.0 + random.uniform(0.2, 0.5)):
                            return False
                        continue
                    else:
                        BotLogger.log(f"Kakera Farm: Harem command still busy after 3 attempts.", preset_name, "WARN")
                        client._farm_release_recent.pop(release_key, None)
                        return False

                if not await guarded_send(channel, "y"):
                    client._farm_release_recent.pop(release_key, None)
                    BotLogger.log(f"Kakera Farm: Could not confirm forcedivorce for {char_name}.", preset_name, "WARN")
                    return False
                BotLogger.log(f"Kakera Farm: Confirmed forcedivorce for {char_name}.", preset_name, "INFO")
                return await active_delay(1.0 + random.uniform(0.1, 0.4))
            return False

    async def start_roll_commands(client, channel, rolls_left, ignore_limit_for_post_roll, key_mode_only_kakera_for_post_roll, logical_roll_cycle_id=None,
                                  is_us_pull: bool = False):
        if client.is_paused or client.key_limit_hit or is_maintenance_active(): return
        if _side_roll_coordinator.handoff_for_side(_account_link_key(client)) is not None:
            # This alt is rolling for its main right now; its own batch waits
            # for the status refresh that follows the hand-off.
            BotLogger.log("Own roll batch skipped: this alt is rolling for the main.", preset_name, "DEBUG", client)
            mark_status_dirty(client, {"rolls"}, reason="side-handoff-busy")
            return
        if client.perk_upgrader is not None and client.perk_upgrader.active:
            BotLogger.log("Own roll batch deferred: a perk-10 upgrade is in progress.", preset_name, "DEBUG", client)
            mark_status_dirty(client, {"rolls"}, reason="perk10-busy")
            return
        give_in_progress = give_flow_busy_reason(for_rolls=True)
        if give_in_progress:
            BotLogger.log(f"Own roll batch deferred: {give_in_progress}.", preset_name, "DEBUG", client)
            mark_status_dirty(client, {"rolls"}, reason="give-busy")
            return
        client.interrupt_rolling = False
        client._roll_interrupt_reason = None
        if channel.id != client.target_channel_id:
            channel = client.get_channel(client.target_channel_id) or client._main_channel or channel

        if (client.farm_character_enabled and client.farm_characters and client.claim_right_available
                and client.farm_forcedivorce_before_roll):
            for farm_name in client.farm_characters:
                if client.is_paused or is_maintenance_active() or client.interrupt_rolling: return
                if not await execute_farm_forcedivorce(
                    client,
                    channel,
                    farm_name,
                    "before rolling (configured timing)",
                ):
                    return

        if client.is_paused or is_maintenance_active() or client.interrupt_rolling: return
        await process_mk_rolls(client, channel, logical_roll_cycle_id)

        reset_soon = False
        if client.next_claim_reset_at_utc:
            diff = (client.next_claim_reset_at_utc - datetime.datetime.now(timezone.utc)).total_seconds()
            if 0 < diff <= 3600: reset_soon = True
        if basic_panic_claim_fallback_active():
            ignore_limit_for_post_roll = True

        is_timing_mode_active = False
        timing_wait_completed = False
        if not is_us_pull and client.time_rolls_to_claim_reset and not client.claim_right_available and reset_soon:
            now_utc = datetime.datetime.now(timezone.utc)
            if client.next_claim_reset_at_utc and client.next_claim_reset_at_utc > now_utc:
                # Mudae resets rolls in the same minute as the claim, so the
                # batch ends just before both resets and may cross into the
                # next cycle; the final admission check allows that once the
                # timing wait is done.
                target_start, _ = normal_roll_start_window(
                    now_utc, client.next_claim_reset_at_utc, rolls_left,
                    client.roll_speed, client.use_slash_rolls,
                    pre_roll_seconds=0.0,
                    safety_margin_seconds=SMART_TIMING_FINISH_LEAD_SECONDS,
                )
                wait_s = (target_start - now_utc).total_seconds()

                if client.roll_reset_at_utc:
                    # Still start before the roll reset race window.
                    latest_start, _ = normal_roll_start_window(
                        now_utc, client.roll_reset_at_utc, 1,
                        client.roll_speed, client.use_slash_rolls,
                        pre_roll_seconds=0.0,
                        safety_margin_seconds=ROLL_BOUNDARY_ATTRIBUTION_GUARD_SECONDS,
                    )
                    max_wait = (latest_start - now_utc).total_seconds()
                    wait_s = min(wait_s, max_wait)

                if wait_s > 2:
                    BotLogger.log(f"Timing rolls for claim reset within the safe roll window. Waiting {wait_s/60:.1f}m.", preset_name, "RESET")
                    if not await active_delay(wait_s):
                        mark_status_dirty(client, {"rolls"}, reason="timed-roll-wait-interrupted")
                        return
                # The timing decision itself is the synchronization point. If
                # the remaining wait is only a few seconds, querying again is
                # especially likely to receive the same rounded claim timer.
                timing_wait_completed = True
                is_timing_mode_active = True
        client.is_timing_mode_active = is_timing_mode_active

        if not is_us_pull:
            owns_transaction = (
                logical_roll_cycle_id is not None
                and getattr(client, "_normal_roll_transaction_cycle_id", None) == logical_roll_cycle_id
            )
            while True:
                ready, _ = await wait_for_tu_inactivity(channel, before_roll=True)
                if not ready:
                    return
                if not owns_transaction:
                    break
                # Smart Timing and channel patience can outlive the earlier
                # snapshot. Keep ownership while refreshing before the first roll.
                # Once Smart Timing has completed its deliberate wait, the
                # already-authoritative roll count is enough to start. A fresh
                # $tu here can still show the rounded pre-reset claim minute
                # and send the same batch back into the wait loop.
                if timing_wait_completed:
                    break
                checked_before = getattr(client, "last_tu_query_utc", None)
                if not await refresh_status_before_rolls(channel, logical_roll_cycle_id):
                    if (client.current_roll_cycle_id != logical_roll_cycle_id
                            or not client.rolling_enabled
                            or not await active_delay(max(10.0, tu_retry_wait(client)))):
                        return
                    continue
                rolls_left = max(0, int(client.rolls_left))
                if client.last_tu_query_utc == checked_before:
                    break
                # Recheck the roll channel after waiting on administrative work.

        # Prerequisites (Auto $rolls, $mk, forcedivorce, pacing, and network
        # jitter) may have consumed the window since this action was scheduled.
        # Revalidate immediately before the first visible normal roll.  A full
        # batch may now cross the boundary safely; only an actually exhausted
        # one-command admission window is deferred.
        now_utc = datetime.datetime.now(timezone.utc)
        full_batch_fits = (
            is_us_pull
            or client.roll_reset_at_utc is None
            or normal_roll_batch_fits_window(
                now_utc,
                client.roll_reset_at_utc,
                rolls_left,
                client.roll_speed,
                client.use_slash_rolls,
            )
        )
        has_usable_window = (
            is_us_pull
            or client.roll_reset_at_utc is None
            or normal_roll_has_usable_window(
                now_utc,
                client.roll_reset_at_utc,
                client.roll_speed,
                client.use_slash_rolls,
                # A finished Smart Timing wait has no prerequisites left.
                pre_roll_seconds=0.0 if timing_wait_completed else NORMAL_ROLL_PREROLL_RESERVE_SECONDS,
            )
        )
        if not full_batch_fits and not has_usable_window:
            if (
                client.normal_roll_action_owner.cycle_id == logical_roll_cycle_id
                and defer_owned_normal_roll_window(logical_roll_cycle_id)
            ):
                BotLogger.log(
                    "Timing Variation: prerequisite delay exhausted the safe roll window; deferring this batch to the next cycle.",
                    preset_name, "WARN", client,
                )
            return
        if (
            not is_us_pull
            and not full_batch_fits
            and has_usable_window
            and client.normal_roll_action_owner.cycle_id == logical_roll_cycle_id
            and client.normal_roll_action_owner.mark_boundary_aware(logical_roll_cycle_id)
        ):
            BotLogger.log(
                "Timing Variation: batch crosses the next reset; starting with reset-aware handoff.",
                preset_name,
                "DEBUG",
                client,
            )

        BotLogger.log(f"Rolling {rolls_left} times" + (" (Reactive)" if client.enable_reactive_self_snipe else ""), preset_name, "INFO")
        # How long a batch takes (best roll claim, last-round check).
        client._best_roll_batch_size = max(1, int(rolls_left or 0))
        client.is_actively_rolling = True
        client.interrupt_rolling = False
        client._rolls_sent = client._rolls_received = 0
        if not getattr(client, "_preserve_collected_rolls", False):
            client.collected_rolls = []
            client.collected_kakera_rolls = []
        client._preserve_collected_rolls = False

        remaining_batch_rolls = max(0, int(rolls_left or 0))
        active_normal_cycle_id = logical_roll_cycle_id or getattr(client, "current_roll_cycle_id", None)
        client._active_normal_roll_cycle_id = active_normal_cycle_id
        client._active_normal_batch_remaining = remaining_batch_rolls
        if client.current_roll_cycle_id == logical_roll_cycle_id:
            client.rolls_left = remaining_batch_rolls
        consecutive_failures = 0
        while remaining_batch_rolls > 0:
            if client.is_paused or is_maintenance_active():
                mark_status_dirty(client, {"rolls"}, reason="rolling-interrupted")
                break
            now_utc = datetime.datetime.now(timezone.utc)
            advance_predicted_reset_cycles(now_utc)
            if (
                (
                    logical_roll_cycle_id is not None
                    and client.current_roll_cycle_id is not None
                    and client.current_roll_cycle_id != logical_roll_cycle_id
                )
                or (
                    active_normal_cycle_id is not None
                    and client.current_roll_cycle_id is not None
                    and client.current_roll_cycle_id != active_normal_cycle_id
                )
            ):
                BotLogger.log(
                    "Roll cycle boundary reached before sending next roll; stopping expired cycle batch.",
                    preset_name, "DEBUG", client
                )
                break
            if client.interrupt_rolling:
                interrupt_reason = getattr(client, "_roll_interrupt_reason", None)
                if interrupt_reason == "roll-limit":
                    remaining_batch_rolls = client.rolls_left = 0
                    break
                if interrupt_reason == "claim-attempt":
                    while (
                        getattr(client, "is_claiming", False)
                        and not client.is_paused
                        and not is_maintenance_active()
                    ):
                        await asyncio.sleep(0.05)
                    if can_resume_claim_interrupted_rolls(client, alt_can_claim=bool(
                            not (client.key_mode or client.claim_right_available or client.rt_available)
                            and alt_claim_counts())):
                        client.interrupt_rolling = False
                        client._roll_interrupt_reason = None
                        BotLogger.log(
                            f"Claim attempt finished. Resuming {remaining_batch_rolls} locally tracked roll(s) without $tu.",
                            preset_name,
                            "INFO",
                        )
                        continue
                    if (
                        getattr(client, "pending_claim", None) is None
                        and not client.is_paused
                        and not is_maintenance_active()
                        and not client.key_limit_hit
                    ):
                        # The claim outcome is settled and the unsent roll count
                        # is still exact. Stop intentionally when no claim path
                        # remains, without turning that known count into a $tu
                        # reconciliation request.
                        client._roll_interrupt_reason = None
                        break
                mark_status_dirty(client, {"rolls"}, reason="rolling-interrupted")
                client._roll_interrupt_reason = None
                break
            if not await hold_while_answering_give():
                mark_status_dirty(client, {"rolls"}, reason="give-confirm-hold-interrupted")
                break
            try:
                client._last_automation_roll_command_token = None
                if not await send_roll_command(
                    channel, roll_command,
                    logical_roll_cycle_id=logical_roll_cycle_id,
                    expected_reset_boundary_utc=client.roll_reset_at_utc,
                ):
                    mark_status_dirty(client, {"rolls"}, reason="roll-send-blocked")
                    break
                client._rolls_sent += 1
                remaining_batch_rolls = max(0, remaining_batch_rolls - 1)
                client._active_normal_batch_remaining = remaining_batch_rolls
                if client.current_roll_cycle_id == logical_roll_cycle_id:
                    client.rolls_left = remaining_batch_rolls
                consecutive_failures = 0

                send_end_utc = datetime.datetime.now(timezone.utc)
                advance_predicted_reset_cycles(send_end_utc)
                if (
                    (
                        logical_roll_cycle_id is not None
                        and client.current_roll_cycle_id is not None
                        and client.current_roll_cycle_id != logical_roll_cycle_id
                    )
                    or (
                        active_normal_cycle_id is not None
                        and client.current_roll_cycle_id is not None
                        and client.current_roll_cycle_id != active_normal_cycle_id
                    )
                ):
                    mark_roll_cycle_count_uncertain(client, client.current_roll_cycle_id, reason="cross-cycle-roll-send-race")
                    record_ambiguous_normal_roll_consumption(
                        client,
                        client.current_roll_cycle_id,
                        getattr(client, "_last_automation_roll_command_token", None),
                    )
                    BotLogger.log(
                        "Roll command crossed reset boundary during send; new cycle roll count marked uncertain.",
                        preset_name, "DEBUG", client
                    )
                    break

                if logical_roll_cycle_id is not None and not is_us_pull:
                    record_definite_normal_roll_consumption(
                        client,
                        logical_roll_cycle_id,
                    )

                roll_delay = (max(2.0, client.roll_speed) if effective_slash_rolls() else client.roll_speed) + random.uniform(0.05, 0.25)
                if not await active_delay(roll_delay):
                    mark_status_dirty(client, {"rolls"}, reason="roll-delay-interrupted")
                    break
            except Exception as exc:
                consecutive_failures += 1
                BotLogger.log(f"Roll send failed ({consecutive_failures}/5): {exc}", preset_name, "WARN")
                if consecutive_failures >= 5:
                    mark_status_dirty(client, {"rolls"}, reason="roll-send-failures")
                    BotLogger.log("Rolling stopped after repeated send failures; status will be refreshed.", preset_name, "ERROR")
                    break
                if not await active_delay(min(8.0, 2 ** (consecutive_failures - 1)) + random.uniform(0.1, 0.3)):
                    mark_status_dirty(client, {"rolls"}, reason="roll-retry-interrupted")
                    break

        timeout, poll_start = 5.0, time.time()
        while not client.is_paused and not client.interrupt_rolling and time.time() - poll_start < timeout and client._rolls_received < client._rolls_sent:
            await asyncio.sleep(0.05)

        client.is_actively_rolling = False
        client._active_normal_roll_cycle_id = None
        client._active_normal_batch_remaining = 0
        deferred_status_fields = client._roll_batch_deferred_status_fields & status_dirty_fields(client)
        client._roll_batch_deferred_status_fields.clear()
        now_utc = datetime.datetime.now(timezone.utc)
        advanced_during_batch = set()
        if client.roll_reset_at_utc is not None and now_utc >= client.roll_reset_at_utc:
            advanced_during_batch = advance_predicted_reset_cycles(now_utc)
        _prune_normal_action_metadata()
        if client.is_paused:
            mark_status_dirty(client, {"rolls"}, reason="pause-during-roll")
            return
        if client.roll_reset_at_utc is not None and now_utc >= client.roll_reset_at_utc:
            if "rolls" not in advanced_during_batch:
                request_status_refresh(
                    {"rolls"},
                    reason="roll-reset-passed-during-rolling-uncertain",
                    urgent=True,
                )
        elif not client.interrupt_rolling and remaining_batch_rolls <= 0 and client._rolls_received >= client._rolls_sent:
            if can_clear_roll_status_after_exact_batch(
                client,
                logical_roll_cycle_id=logical_roll_cycle_id,
                deferred_status_fields=deferred_status_fields,
            ):
                clear_status_dirty(client, {"rolls"})
            # The locally tracked batch is complete, but the cached $tu still
            # describes the rolls that were just sent.  When Auto $us is
            # enabled, refresh now so check_rolls_left_tu can see zero normal
            # rolls and immediately pull the configured saved rolls instead
            # of sleeping until the cache expires.
            if pending_roll_work()[1]:
                request_status_refresh(
                    {"rolls"},
                    reason="normal-rolls-complete-auto-us",
                    urgent=True,
                )
        elif remaining_batch_rolls <= 0:
            # Discord can drop one or more roll embeds even though every local
            # roll command was sent. Never trust the pre-roll cache in that
            # state: it can sleep past the reset and skip Auto $us entirely.
            request_status_refresh(
                {"rolls"},
                reason="normal-roll-responses-missing",
                urgent=True,
            )

        unresolved_fields = status_dirty_fields(client)
        if unresolved_fields:
            request_status_refresh(
                unresolved_fields, reason="roll-batch-deferred-status", urgent=True,
            )

        if not getattr(client, 'immediate_kakera_click', True) and getattr(client, 'collected_kakera_rolls', []):
            BotLogger.log("Processing collected rolls for Kakera priority collection...", preset_name, "INFO")

            prio_map = {k.strip(): (idx + 1) * 10 for idx, k in enumerate(reversed(client.kakera_priority_order))}
            for s in client.sphere_emojis: prio_map[s] = 999
            prio_map['kakeraP'] = 999

            clickable_by_identity = {}
            for msg in unique_messages_by_id(client.collected_kakera_rolls):
                if not msg.embeds or not msg.components:
                    continue
                embed = msg.embeds[0]
                for row_idx, comp in enumerate(msg.components):
                    for child_idx, btn in enumerate(comp.children):
                        if hasattr(btn.emoji, 'name') and btn.emoji.name:
                            name = btn.emoji.name
                            name_clean = name.rstrip('2')

                            if kakera_button_is_eligible(btn, (*KAKERA_EMOJIS, "kakeraG", "kakeraT"), None):
                                chaos_count = count_chaos_keys(embed)
                                has_sp_perk = has_perk_eight_discount(kakera_embed_text(embed))
                                is_sphere = is_character_sphere_emoji(name)
                                is_free = is_sphere or name_clean == 'kakeraP' or is_green_kakera(btn)
                                identity = kakera_interaction_key(msg.id, (row_idx, child_idx), name)
                                if identity is None or client.kakera_interaction_ledger.is_claimed(identity):
                                    continue
                                prio = prio_map.get(name_clean, 0)
                                if is_sphere or name_clean == 'kakeraP' or check_is_green(btn):
                                    prio = 999

                                clickable_by_identity.setdefault(identity, {
                                    'btn': btn,
                                    'custom_id': btn.custom_id,
                                    'pos': (row_idx, child_idx),
                                    'emoji_name': name,
                                    'priority': prio,
                                    'message': msg,
                                    'has_reaction_cooldown_bypass': (
                                        chaos_count > 0 or has_sp_perk or is_free
                                    ),
                                    'char_name': (embed.author.name if embed.author else "Unknown").strip(),
                                    'identity': identity,
                                })

            # Keep the user's Kakera priority order globally, then prefer a
            # same-priority Perk 8/Chaos click that can bypass the cooldown.
            clickable_buttons = list(clickable_by_identity.values())
            clickable_buttons.sort(
                key=lambda item: queued_kakera_sort_key(
                    item['priority'], item['has_reaction_cooldown_bypass']
                ),
                reverse=True,
            )

            for item in clickable_buttons:
                msg = item['message']
                custom_id = item['custom_id']
                pos = item['pos']
                name = item['emoji_name']
                char_name = item['char_name']

                msg_id = msg.id
                # Update target message reference to avoid stale element exceptions
                try:
                    refreshed = await channel.fetch_message(msg_id)
                    if not hasattr(refreshed, "embeds"):
                        refreshed.embeds = msg.embeds
                    msg = refreshed
                    btn = find_refreshed_component_button(
                        msg.components,
                        custom_id=custom_id,
                        position=pos,
                        emoji_name=name,
                    )
                    if btn is None:
                        continue
                except Exception:
                    continue

                if getattr(btn, 'disabled', False):
                    continue

                async with get_kakera_action_lock():
                    if client.debug_mode:
                        ws_ref = getattr(client, 'ws', None)
                        sid = getattr(ws_ref, 'session_id', None) if ws_ref else None
                        BotLogger.log(f"Kakera Click: custom_id={getattr(btn, 'custom_id', 'N/A')} | name={name} | session_id={sid}", preset_name, "DEBUG", client)

                    try:
                        click_ok = await click_kakera_with_confirmation(
                            channel,
                            msg,
                            btn,
                            custom_id=custom_id,
                            position=pos,
                            emoji_name=name,
                            character_name=char_name,
                        )
                        if not click_ok:
                            continue
                        if not is_character_sphere_emoji(name):
                            estimated_power = get_current_dk_power()
                            power_text = f"{estimated_power}%" if estimated_power is not None else "unknown"
                            BotLogger.log(f"Kakera click sent: {char_name} [{name}] (Estimated Pw: {power_text})", preset_name, "KAKERA")
                        client._last_kakera_click_ts = time.time()
                        if not await active_delay(0.6):
                            return
                    except discord.HTTPException as e:
                        BotLogger.log(f"Kakera click failed (HTTP {getattr(e, 'status', '?')}): {getattr(e, 'text', str(e))[:100]}", preset_name, "ERROR")
                    except Exception as e:
                        BotLogger.log(f"Kakera click error: {e}", preset_name, "ERROR")

            # What this account left on its queued rolls may go to another account of the profile.
            for msg in unique_messages_by_id(client.collected_kakera_rolls):
                schedule_kakera_share(msg)
            client.collected_kakera_rolls.clear()

        if is_timing_mode_active:
            now_utc = datetime.datetime.now(timezone.utc)
            if client.next_claim_reset_at_utc and client.next_claim_reset_at_utc > now_utc:
                remaining_s = (client.next_claim_reset_at_utc - now_utc).total_seconds()
                if 0 < remaining_s <= 120:
                    BotLogger.log(f"Waiting {remaining_s:.1f}s for claim reset boundary...", preset_name, "RESET")
                    await active_delay(remaining_s + 0.5)
            client.claim_right_available = True
            client.claim_cooldown_until_utc = None
            refresh_predicted_claim_and_rt()
            claimed = False
            if client.collected_rolls:
                BotLogger.log(f"Smart Timing: Processing {len(client.collected_rolls)} collected roll(s) at claim reset.", preset_name, "CLAIM")
                try:
                    claimed = await handle_mudae_messages(
                        client,
                        channel,
                        client.collected_rolls,
                        ignore_limit_for_post_roll or client.current_min_kakera_for_roll_claim == 0,
                        False,
                    )
                except Exception as e:
                    BotLogger.log(f"Smart Timing post-roll processing error: {e}", preset_name, "ERROR")
                if claimed:
                    client.collected_rolls.clear()
                    client._claim_reset_rolls_pending = False
                else:
                    client._claim_reset_rolls_pending = True
            if status_dirty_fields(client):
                request_status_refresh({"claim"}, reason="timing-reset-ambiguity", urgent=True)
                BotLogger.log("Smart Timing finished with ambiguous claim state; requesting status sync.", preset_name, "CHECK")
            else:
                BotLogger.log("Smart Timing finished at the predicted claim reset without a boundary status sync.", preset_name, "CHECK")
        else:
            in_panic_hour = False
            if client.next_claim_reset_at_utc:
                now_utc = datetime.datetime.now(timezone.utc)
                claim_reset_mins = (client.next_claim_reset_at_utc - now_utc).total_seconds() / 60.0
                if claim_reset_mins <= getattr(client, 'panic_roll_minutes', 5) or claim_reset_mins <= 60:
                    in_panic_hour = True

            should_process_collected = False
            if not getattr(client, 'enable_reactive_self_snipe', True):
                should_process_collected = True
            elif getattr(client, 'enable_hybrid_panic_claim', False) and in_panic_hour:
                should_process_collected = True

            auto_rolls_will_extend = (
                logical_roll_cycle_id is not None
                and not is_us_pull
                and evaluate_daily_rolls() == "execute"
            )
            if auto_rolls_will_extend:
                should_process_collected = False
                BotLogger.log(
                    "Auto $rolls is eligible to extend this round; deferring collected rolls panic claim.",
                    preset_name,
                    "DEBUG",
                    client,
                )

            if should_process_collected and client.collected_rolls:
                BotLogger.log(f"Processing {len(client.collected_rolls)} collected rolls immediately.", preset_name, "INFO")
                try:
                    await handle_mudae_messages(client, channel, client.collected_rolls, ignore_limit_for_post_roll, key_mode_only_kakera_for_post_roll)
                except Exception as e:
                    BotLogger.log(f"Defer-roll processing error: {e}", preset_name, "ERROR")
                client.collected_rolls.clear()
        client.is_timing_mode_active = False
        await active_delay(1.0 + random.uniform(0.1, 0.5))
        if (not is_us_pull and client._rolls_sent > 0
                and not (not is_timing_mode_active and auto_rolls_will_extend)):
            await ask_sides_to_roll_for_main()

    # ------------------------------------------------------------------
    # Side rolls: an alt rolls for the main when the main found nothing
    # ------------------------------------------------------------------
    def side_handoff_log(message, level="INFO"):
        BotLogger.log(message, preset_name, level, client)

    async def roll_for_main(handoff):
        """Alt: roll this account's own rolls so the main can claim from them.

        Uses the normal roll sender, pacing, pause and maintenance checks. The
        alt's own claim is not spent here (see the hand-off branch in on_message).
        """
        if client.is_paused or client.key_limit_hit or is_maintenance_active():
            return 0
        channel = client.get_channel(client.target_channel_id) or client._main_channel
        if channel is None:
            raise RuntimeError("roll channel is not available")
        ready, _ = await wait_for_tu_inactivity(channel, before_roll=True)
        if not ready:
            return 0
        to_send = max(0, int(client.rolls_left or 0))
        if to_send <= 0 or handoff.should_stop():
            return 0
        BotLogger.log(f"Rolling {to_send} times for the main", preset_name, "INFO")
        client.is_actively_rolling = True
        client.interrupt_rolling = False
        client._rolls_sent = client._rolls_received = 0
        sent = 0
        try:
            while to_send > 0:
                if client.is_paused or is_maintenance_active() or client.interrupt_rolling or handoff.should_stop():
                    break
                if not await send_roll_command(
                    channel, roll_command,
                    expected_reset_boundary_utc=client.roll_reset_at_utc,
                ):
                    break
                sent += 1
                client._rolls_sent += 1
                to_send -= 1
                client.rolls_left = to_send
                roll_delay = (max(2.0, client.roll_speed) if effective_slash_rolls() else client.roll_speed) + random.uniform(0.05, 0.25)
                if not await active_delay(roll_delay):
                    break
            poll_start = time.time()
            while (not client.is_paused and time.time() - poll_start < 5.0
                   and client._rolls_received < client._rolls_sent and not handoff.should_stop()):
                if not await active_delay(0.05):
                    break
        finally:
            client.is_actively_rolling = False
            # The local count is a best guess once another account claimed
            # mid-batch; let the next $tu settle it.
            mark_status_dirty(client, {"rolls"}, reason="side-handoff-rolls")
            request_status_refresh({"rolls"}, reason="side-handoff-rolls")
        return sent

    client._account_link.roll_for_main = roll_for_main

    async def ask_sides_to_roll_for_main():
        """Main: its rolls ended with the claim unused and nothing claimable."""
        if client._account_link.account_index != 1 or not getattr(client, "side_rolls_for_main", False):
            return
        if not _coop.side_turns_allowed(client.key_mode):
            # Key mode: every account rolls on its own schedule; nobody takes turns.
            note_key_mode_independent()
            return
        if (not client.claim_right_available or client.is_paused or key_limit_blocks(client, AREA_OTHER)
                or getattr(client, "is_claiming", False) or getattr(client, "pending_claim", None) is not None
                or is_key_mode_kakera_only() or is_maintenance_active()):
            return
        if not _side_roll_coordinator.sides_for(client._account_link):
            # No alt running: nothing to ask, nothing to report.
            return
        try:
            await _side_roll_coordinator.run_for_main(
                client._account_link,
                log=side_handoff_log,
                settle=lambda: active_delay(1.5 + random.uniform(0.1, 0.4)),
                timeout_seconds=SIDE_HANDOFF_TIMEOUT_SECONDS,
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            BotLogger.log(f"Side roll hand-off error: {e}", preset_name, "ERROR")

    async def judge_side_roll_for_main(handoff, message):
        """Main: judge a card an alt rolled with the main's own rules."""
        embed = message.embeds[0]
        card = (embed.author.name if embed.author else "Unknown").strip()
        claimed = False
        try:
            if client.claim_right_available and not handoff.should_stop():
                claimed = await handle_mudae_messages(client, message.channel, [message], False, False)
        except Exception as e:
            BotLogger.log(f"Side roll processing error: {e}", preset_name, "ERROR")
        handoff.record_main_decision(message.id, claimed, card if claimed else None)
        if claimed:
            BotLogger.log(f"Main claimed {card} from {handoff.side_name}'s roll", preset_name, "CLAIM")

    async def process_own_roll_for_main(handoff, message):
        """Alt: a card this account rolled for its main."""
        handoff.note_side_roll()
        if client.is_actively_rolling:
            client._rolls_received += 1
        if handoff.claim_leftovers:
            waited = 0.0
            while (handoff.main_decision(message.id) is None and not handoff.closed
                   and waited < SIDE_LEFTOVER_DECISION_WAIT_SECONDS):
                if not await active_delay(0.1):
                    return
                waited += 0.1
            if handoff.main_decision(message.id) is False:
                try:
                    if await handle_mudae_messages(client, message.channel, [message], False, False):
                        card = (message.embeds[0].author.name if message.embeds[0].author else "Unknown").strip()
                        BotLogger.log(f"Alt kept leftover {card} the main passed on.", preset_name, "CLAIM")
                except Exception as e:
                    BotLogger.log(f"Leftover claim error: {e}", preset_name, "ERROR")
        schedule_kakera_share(message)  # this roll's kakera may go to another account

    async def execute_auto_divorce(client, channel, char_name):
        try:
            if not await active_delay(random.uniform(1.5, 2.5)): return False
            if not await guarded_send(channel, f"{client.mudae_prefix}divorce {char_name}"): return False
            BotLogger.log(f"Auto-Divorce: Initiating divorce for {char_name}...", preset_name, "INFO")
            if not await active_delay(random.uniform(1.5, 2.5)): return False

            char_tag = f"**{char_name.lower()}**"
            confirm = False
            async for msg in channel.history(limit=8):
                if msg.author.id == TARGET_BOT_ID and msg.content:
                    c = msg.content.lower()
                    if char_tag in c and ("(y/n" in c or "yes/no" in c or "(y /" in c):
                        confirm = True
                        break
            if not confirm: return False

            if not await active_delay(random.uniform(1.5, 2.5)): return False
            if not await guarded_send(channel, "y"): return False
            if not await active_delay(random.uniform(1.5, 2.5)): return False

            bot_u = client.user.name.lower()
            bot_d = (client.user.display_name or client.user.name).lower()
            success = False
            earned = None
            async for msg in channel.history(limit=8):
                if msg.author.id == TARGET_BOT_ID and msg.content:
                    c = msg.content.lower()
                    if char_tag in c and (f"**{bot_u}**" in c or f"**{bot_d}**" in c):
                        success = True
                        m_k = re.search(REGEX_PATTERNS["KAKERA_EARNED"], msg.content)
                        if m_k: earned = int(m_k.group(1))
                        break
            if success:
                BotLogger.log(f"Auto-Divorce: Divorced {char_name}" + (f" (+{earned} kakera)" if earned else ""), preset_name, "KAKERA")
                return True
        except Exception as e:
            BotLogger.log(f"Auto-Divorce error: {e}", preset_name, "ERROR")
        return False

    def prepare_pending_claim(msg, char_name, is_snipe_action, character_kakera, character_series, consumes_claim, is_rt_claim=False):
        pending = {
            "message_id": getattr(msg, 'id', None),
            "channel": getattr(msg, 'channel', None),
            "character_name": char_name,
            "is_snipe_action": bool(is_snipe_action),
            "character_kakera": int(character_kakera or 0),
            "character_series": character_series or "",
            "consumes_claim": bool(consumes_claim),
            "claim_was_available": bool(client.claim_right_available),
            "is_rt_claim": bool(is_rt_claim),
            "protect_from_auto_divorce": bool(
                msg.embeds
                and is_wish_or_starwish(msg, msg.embeds[0])
            ),
            "created_monotonic": time.monotonic(),
            "confirmation_min_id": max(
                getattr(msg, "id", 0) or 0,
                discord.utils.time_snowflake(datetime.datetime.now(timezone.utc)),
            ),
            "finalized": False,
        }
        client.pending_claim = pending
        client._claim_text_evidence = None
        event = getattr(client, '_claim_evidence_event', None)
        if event is not None:
            event.clear()
        return pending

    def clear_pending_claim(pending=None):
        if pending is not None and client.pending_claim is not pending:
            return
        client.pending_claim = None
        client._claim_text_evidence = None
        event = getattr(client, '_claim_evidence_event', None)
        if event is not None:
            event.clear()

    def release_failed_claim(message_id, pending=None):
        clear_pending_claim(pending)
        client.processed_claim_messages.discard(message_id)
        _claim_coordinator.release_all(message_id)

    async def finalize_successful_claim(pending, channel, verification_source):
        if pending.get("finalized"):
            return
        pending["finalized"] = True
        _claim_coordinator.mark_completed(pending.get("message_id"))
        client.claim_retry_counts.pop(pending.get("message_id"), None)
        char_name = pending["character_name"]
        character_kakera = pending["character_kakera"]
        character_series = pending["character_series"]
        consumes_claim = pending["consumes_claim"]
        is_snipe_action = pending["is_snipe_action"]
        lbl = "Snipe Verification" if is_snipe_action else "Claim Verification"
        BotLogger.log(f"{lbl}: SUCCESS! We got {char_name}. ({verification_source})", preset_name, "CLAIM")
        check_harem_after_claim()

        now = datetime.datetime.now(timezone.utc)
        if consumes_claim:
            adaptive_slash_ledger.record(
                getattr(channel, "id", None), char_name, pending.get("message_id")
            )
            client.claim_right_available = False
            # Smart Timing only keeps rolls going until the fresh claim is
            # used. Once it is, an interrupted batch must stop like any other.
            client.is_timing_mode_active = False
            base = client.next_claim_reset_at_utc
            delta = datetime.timedelta(minutes=client.claim_interval)
            if base is None:
                base = cooldown_deadline(now, client.claim_interval)
            while base <= now:
                base += delta
            client.next_claim_reset_at_utc = base
            client.claim_cooldown_until_utc = base
            client._dynamic_claim_cycle_reset_verified = True
            BotLogger.log(
                f"Claim deadline updated: source=verified-successful-claim old={getattr(client, '_dynamic_claim_cycle_deadline_utc', None)} new={base}",
                preset_name,
                "DEBUG",
                client,
            )
            client._claim_reset_refresh_requested = False
            clear_status_dirty(client, {"claim"})

        if client.is_paused:
            BotLogger.log("Post-claim actions skipped because the bot is paused.", preset_name, "INFO")
            return

        farm_character_claimed = (
            client.farm_character_enabled
            and is_farm_character_name(char_name)
        )
        post_claim_farm_mode = farm_character_claimed and client.farm_forcedivorce_after_claim
        farm_release_sent = False

        if post_claim_farm_mode:
            farm_release_sent = await execute_farm_forcedivorce(
                client,
                channel,
                char_name,
                "after verified claim (configured timing)",
            )

        if client.auto_divorce_enabled and not farm_character_claimed:
            is_blacklisted = bool(
                client.auto_divorce_protect_wishes
                and pending.get("protect_from_auto_divorce")
            )
            if is_blacklisted:
                BotLogger.log(
                    f"Auto-Divorce: {char_name} is wished/starwished. Keeping character.",
                    preset_name,
                    "INFO",
                )
            elif char_name.lower() in getattr(client, 'auto_divorce_blacklist', set()):
                is_blacklisted = True
                BotLogger.log(f"Auto-Divorce: {char_name} is in the blacklist. Keeping character.", preset_name, "INFO")
            elif character_series and getattr(client, 'auto_divorce_blacklist_series', []):
                for series_keyword in client.auto_divorce_blacklist_series:
                    if series_keyword in character_series.lower():
                        is_blacklisted = True
                        BotLogger.log(f"Auto-Divorce: {char_name} series ({character_series[:60]}) matches blacklist series keyword '{series_keyword}'. Keeping character.", preset_name, "INFO")
                        break
            if not is_blacklisted:
                should_divorce = character_kakera > 0 and character_kakera <= client.auto_divorce_max_kakera
                reason = f"kakera {character_kakera} <= {client.auto_divorce_max_kakera}" if should_divorce else ""
                if not should_divorce and character_series and client.auto_divorce_series:
                    should_divorce = any(series_keyword in character_series.lower() for series_keyword in client.auto_divorce_series)
                    if should_divorce:
                        reason = f"series match in '{character_series[:60]}'"
                if should_divorce:
                    BotLogger.log(f"Auto-Divorce: {char_name} qualifies ({reason}).", preset_name, "INFO")
                    await execute_auto_divorce(client, channel, char_name)

        if (consumes_claim and client.auto_rt_after_claim and bot_may_use_rt()
                and not client.is_paused and not farm_character_claimed):
            mins_to_reset = ((client.next_claim_reset_at_utc - now).total_seconds() / 60.0) if client.next_claim_reset_at_utc else None
            # Preserve the default cycle's final-third saving window without
            # blocking every post-claim $rt on hourly (or shorter) cycles.
            rt_saving_window = min(60.0, client.claim_interval / 3.0)
            if mins_to_reset is not None and mins_to_reset < rt_saving_window:
                BotLogger.log(f"Auto $rt: SKIPPED — resets soon ({mins_to_reset:.0f}m).", preset_name, "INFO")
            elif client.rolling_enabled and not client.is_actively_rolling:
                BotLogger.log("Auto $rt: SKIPPED — rolling sequence finished.", preset_name, "INFO")
            else:
                BotLogger.log(f"Auto $rt: Sending $rt after claiming {char_name}.", preset_name, "CLAIM")
                try:
                    await send_rt_command(channel)
                except Exception as e:
                    BotLogger.log(f"Auto $rt failed: {e}", preset_name, "ERROR")

        if farm_character_claimed and consumes_claim and client.auto_rt_after_claim and bot_may_use_rt():
            if post_claim_farm_mode:
                if farm_release_sent and await send_rt_command(channel):
                    BotLogger.log(f"Kakera Farm: $rt restored after releasing {char_name}.", preset_name, "CLAIM")
            elif await send_rt_command(channel):
                await execute_farm_forcedivorce(
                    client,
                    channel,
                    char_name,
                    "after $rt (solo/key mode)",
                )

        if is_snipe_action and client.enable_snipe_chat_reactions and client.snipe_chat_messages:
            schedule_snipe_chat_message(channel, client.snipe_chat_messages, "Snipe chat reaction")

    def retry_pending_claim_from_cached_state(pending, pending_channel):
        """Retry one unconfirmed click without spending time on a redundant $tu."""
        message_id = pending.get("message_id")
        retry_count = client.claim_retry_counts.get(message_id, 0)
        if (
            message_id is None
            or retry_count >= 1
            or client.is_paused
            or pending.get("rejected_by_cooldown")
            or pending.get("ack_delayed")
            or not pending.get("claim_was_available")
            or not client.claim_right_available
            # Another account of the profile tries this card next (one account at a time).
            or _alt_roll_board.another_taker_waits(message_id, _account_link_key(client))
        ):
            return False

        # The click was made while a verified claim right was cached.  Do not
        # block a live snipe window on a round trip to $tu just to rediscover
        # that same state.  The retry helper refetches the roll and only clicks
        # again if its claim button is still present.
        clear_pending_claim(pending)
        client.processed_claim_messages.discard(message_id)
        client.claim_retry_counts[message_id] = retry_count + 1
        client.loop.create_task(retry_pending_claim_after_release(
            pending,
            pending_channel,
            f"Retrying {pending['character_name']} once from the cached ready claim state.",
        ))
        return True

    async def retry_pending_claim_after_release(pending, pending_channel, retry_log):
        message_id = pending.get("message_id")
        try:
            for _ in range(30):
                if not client.is_claiming and not _claim_coordinator.is_reserved(message_id):
                    break
                if not await active_delay(0.1):
                    return
            if client.is_claiming or _claim_coordinator.is_reserved(message_id):
                BotLogger.log(f"Claim retry timed out while releasing {pending['character_name']}.", preset_name, "WARN")
                return
            retry_message = await pending_channel.fetch_message(message_id)
            retry_embed = retry_message.embeds[0] if retry_message.embeds else None
            if retry_embed and has_claim_option(retry_message, retry_embed, client.claim_emojis):
                BotLogger.log(retry_log, preset_name, "CLAIM")
                await claim_character(
                    client,
                    pending_channel,
                    retry_message,
                    is_snipe=pending.get("is_snipe_action", False),
                    kakera_value=pending.get("character_kakera", 0),
                )
            else:
                schedule_claim_fallback(message_id, pending['character_name'])
        except Exception as exc:
            BotLogger.log(f"Claim retry check failed: {exc}", preset_name, "WARN")

    async def resolve_pending_claim_from_status(claim_available, channel):
        pending = getattr(client, 'pending_claim', None)
        if not pending or not pending.get("consumes_claim"):
            return
        if time.monotonic() - pending["created_monotonic"] > 45:
            BotLogger.log("Expired unresolved claim verification; status is now synchronized from $tu.", preset_name, "WARN")
            client.claim_retry_counts.pop(pending.get("message_id"), None)
            clear_pending_claim(pending)
            return
        pending_channel = pending.get("channel") or channel
        if claim_available is None:
            return
        if pending.get("rejected_by_cooldown"):
            message_id = pending.get("message_id")
            retry_count = client.claim_retry_counts.get(message_id, 0)
            can_retry = bool(claim_available or client.rt_available)
            clear_pending_claim(pending)
            if message_id is not None and retry_count < 1 and can_retry and not client.is_paused:
                # Only release the message when a real retry path exists.
                # Otherwise the same stale roll can be picked up again and
                # trigger another rejection -> $tu cycle.
                client.processed_claim_messages.discard(message_id)
                client.claim_retry_counts[message_id] = retry_count + 1
                retry_method = "claim right" if claim_available else "$rt"
                client.loop.create_task(retry_pending_claim_after_release(
                    pending,
                    pending_channel,
                    f"Retrying {pending['character_name']} once with {retry_method} after Mudae rejected the stale claim state.",
                ))
            elif not can_retry:
                BotLogger.log(
                    f"Claim Verification: FAILED. {pending['character_name']} was not claimed and neither a claim right nor $rt is ready.",
                    preset_name,
                    "WARN",
                )
            return
        if claim_available:
            BotLogger.log(f"Claim Verification: FAILED. {pending['character_name']} was not claimed; claim right is still ready.", preset_name, "WARN")
            clear_pending_claim(pending)
            message_id = pending.get("message_id")
            retry_count = client.claim_retry_counts.get(message_id, 0)
            client.processed_claim_messages.discard(message_id)
            if message_id is not None and retry_count < 1 and not client.is_paused:
                client.claim_retry_counts[message_id] = retry_count + 1
                client.loop.create_task(retry_pending_claim_after_release(
                    pending,
                    pending_channel,
                    f"Retrying {pending['character_name']} once after $tu confirmed the claim was not consumed.",
                ))
            else:
                schedule_claim_fallback(message_id, pending['character_name'])
            return
        BotLogger.log(
            f"Claim Verification: {pending['character_name']} remains unconfirmed. "
            "$tu shows a consumed claim, but does not identify who was claimed.",
            preset_name, "WARN",
        )
        clear_pending_claim(pending)

    async def verify_snipe_outcome(client, channel, msg, pending):
        char_name = pending["character_name"]
        lbl = "Snipe Verification" if pending["is_snipe_action"] else "Claim Verification"
        evidence = None
        # A cached ready claim is enough to make one safe, immediate retry.
        # Keep its grace period short so a lost interaction cannot consume the
        # whole external-snipe window before the retry is sent.  $rt/cooldown
        # claims keep the longer confirmation period because their cached
        # state is not independently retryable.
        is_own_roll_fast_retry = bool(
            not pending.get("is_snipe_action")
            and pending.get("consumes_claim")
            and pending.get("claim_was_available")
            and client.claim_right_available
        )
        verification_seconds = 1.0 if is_own_roll_fast_retry else 5.0
        deadline = time.monotonic() + verification_seconds

        def current_text_evidence():
            if client.pending_claim is not pending:
                return None
            text_ev = getattr(client, '_claim_text_evidence', None)
            if text_ev is not None and getattr(text_ev, 'outcome', None) in (ClaimOutcome.SUCCESS, ClaimOutcome.FAILURE):
                return text_ev
            return None

        while time.monotonic() < deadline:
            event = getattr(client, '_claim_evidence_event', None)
            if event is not None:
                event.clear()

            if client.pending_claim is not pending:
                return ClaimOutcome.SUCCESS if pending.get("finalized") else ClaimOutcome.INCONCLUSIVE

            text_evidence = current_text_evidence()
            if text_evidence is not None:
                evidence = text_evidence
                break

            try:
                refreshed = await channel.fetch_message(msg.id)
                if refreshed.embeds:
                    owner = get_character_owner(refreshed.embeds[0])
                    owner_evidence = classify_claim_owner(
                        owner,
                        claim_identities(getattr(refreshed, "guild", None) or getattr(channel, "guild", None)),
                        user_id=getattr(client.user, 'id', None),
                    )
                    if owner_evidence.outcome in (ClaimOutcome.SUCCESS, ClaimOutcome.FAILURE):
                        evidence = owner_evidence
                        break
            except Exception:
                pass

            if client.pending_claim is not pending:
                return ClaimOutcome.SUCCESS if pending.get("finalized") else ClaimOutcome.INCONCLUSIVE

            text_evidence = current_text_evidence()
            if text_evidence is not None:
                evidence = text_evidence
                break

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break

            if event is None:
                await asyncio.sleep(min(0.75, remaining))
            else:
                try:
                    await asyncio.wait_for(event.wait(), timeout=min(0.75, remaining))
                except asyncio.TimeoutError:
                    pass

            if client.pending_claim is not pending:
                return ClaimOutcome.SUCCESS if pending.get("finalized") else ClaimOutcome.INCONCLUSIVE

            text_evidence = current_text_evidence()
            if text_evidence is not None:
                evidence = text_evidence
                break

        if client.pending_claim is not pending:
            return ClaimOutcome.SUCCESS if pending.get("finalized") else ClaimOutcome.INCONCLUSIVE

        text_evidence = current_text_evidence()
        if text_evidence is not None:
            evidence = text_evidence

        if evidence is None:
            try:
                async for history_message in channel.history(limit=20):
                    if not claim_text_message_matches_attempt(history_message, pending):
                        continue
                    candidate = classify_claim_text(
                        history_message.content,
                        char_name,
                        claim_identities(getattr(history_message, "guild", None) or getattr(channel, "guild", None)),
                        user_id=getattr(client.user, 'id', None),
                    )
                    if candidate.outcome in (ClaimOutcome.SUCCESS, ClaimOutcome.FAILURE):
                        evidence = candidate
                        break
            except Exception:
                pass

        if client.pending_claim is not pending:
            return ClaimOutcome.SUCCESS if pending.get("finalized") else ClaimOutcome.INCONCLUSIVE

        text_evidence = current_text_evidence()
        if text_evidence is not None:
            evidence = text_evidence

        if evidence is not None and evidence.outcome == ClaimOutcome.SUCCESS:
            await finalize_successful_claim(pending, channel, evidence.source)
            clear_pending_claim(pending)
            return ClaimOutcome.SUCCESS
        if evidence is not None and evidence.outcome == ClaimOutcome.FAILURE:
            BotLogger.log(f"{lbl}: FAILED. Taken by {evidence.winner or 'someone else'}.", preset_name, "WARN")
            client.claim_retry_counts.pop(pending.get("message_id"), None)
            _claim_coordinator.mark_completed(pending.get("message_id"))
            clear_pending_claim(pending)
            clear_status_dirty(client, {"claim"})
            schedule_claim_fallback(pending.get("message_id"), char_name)
            return ClaimOutcome.FAILURE

        if pending.get("consumes_claim") and retry_pending_claim_from_cached_state(pending, channel):
            BotLogger.log(
                f"{lbl}: Inconclusive after {verification_seconds:.1f}s; "
                "claim is still cached as ready, retrying the live roll once without $tu.",
                preset_name,
                "WARN",
            )
            return ClaimOutcome.INCONCLUSIVE

        BotLogger.log(f"{lbl}: Inconclusive. Refreshing $tu before changing claim state.", preset_name, "WARN")
        if pending.get("consumes_claim"):
            request_status_refresh({"claim"}, reason="claim-verification-inconclusive", urgent=True)
        else:
            clear_pending_claim(pending)
        return ClaimOutcome.INCONCLUSIVE
    async def claim_refreshed_candidate(channel, message, value):
        # A combined normal/$rolls batch can outlive its first buttons.
        # Refresh only candidates we are about to claim, not every roll.
        try:
            current = await channel.fetch_message(message.id)
        except Exception as exc:
            BotLogger.log(f"Skipping cached claim: could not refresh roll {message.id}: {exc}", preset_name, "WARN")
            return False
        if not current or not current.embeds:
            return False
        current_embed = current.embeds[0]
        if get_character_owner(current_embed) or not has_claim_option(current, current_embed, client.claim_emojis):
            return False
        return await claim_character(client, channel, current, kakera_value=value)

    def remember_claim_fallbacks(message_id, channel, candidates):
        """Keep the next best rolls of a batch in case this claim does not land."""
        candidates = list(candidates)[:CLAIM_FALLBACK_MAX_CANDIDATES]
        client._claim_fallback = {
            "after": message_id,
            "channel": channel,
            "candidates": candidates,
            "expires_monotonic": time.monotonic() + CLAIM_FALLBACK_WINDOW_SECONDS,
        } if candidates else None

    def schedule_claim_fallback(failed_message_id, failed_name):
        """Try the next best roll once a claim is known to have failed."""
        fallback = getattr(client, "_claim_fallback", None)
        if not fallback or fallback.get("after") != failed_message_id:
            return False
        client._claim_fallback = None
        if (time.monotonic() > fallback["expires_monotonic"] or client.is_paused
                or not client.claim_right_available or is_key_mode_kakera_only()):
            return False
        client.loop.create_task(claim_next_fallback(fallback, failed_name))
        return True

    async def claim_next_fallback(fallback, failed_name):
        channel = fallback["channel"]
        try:
            for _ in range(30):
                if not client.is_claiming:
                    break
                if not await active_delay(0.1):
                    return
            candidates = fallback["candidates"]
            for index, (message, name, value, _) in enumerate(candidates):
                if not client.claim_right_available or client.is_paused:
                    return
                if message.id in client.processed_claim_messages or _claim_coordinator.is_reserved(message.id):
                    continue
                BotLogger.log(f"Claim fallback: {failed_name} did not land, trying the next best roll {name} ({value} ka).", preset_name, "CLAIM")
                if await claim_refreshed_candidate(channel, message, value):
                    remember_claim_fallbacks(message.id, channel, candidates[index + 1:])
                    return
        except Exception as exc:
            BotLogger.log(f"Claim fallback check failed: {exc}", preset_name, "WARN")

    # ------------------------------------------------------------------
    # Main and alts of one profile claim each other's good rolls
    # (pure logic in mudae_core.alt_roll_claim; the claim itself goes through
    # claim_character and _claim_coordinator as usual).
    # ------------------------------------------------------------------
    def smart_mode_on():
        """Smart mode with either switch on: whoever can claim takes it, whoever rolled it."""
        return _alt_claim.smart_on(getattr(client, _alt_claim.MODE_SETTING, None),
                                   getattr(client, _alt_claim.SETTING, False),
                                   getattr(client, _alt_claim.MIRROR_SETTING, False))

    def alt_handoff_on():
        """Alts claim good rolls made by the main (smart mode counts both switches as on),
        also implied by "Main keeps rolling while an alt can claim"."""
        return bool(smart_mode_on() or _coop.handoff_enabled(
            getattr(client, _alt_claim.MIRROR_SETTING, False), getattr(client, _coop.ROLL_ON_SETTING, False)))

    def this_account_is_main():
        return client._account_link.account_index == 1

    def sibling_links():
        """The other running accounts of this profile: the main first, then the alts in order."""
        return _profile_accounts.siblings(client._account_link)

    def sibling_user_ids():
        return {handle.user_id for handle in sibling_links() if handle.user_id is not None}

    def roll_owner_is_sibling(owner_id):
        """Was this roll made by another running account of this profile?"""
        return owner_id is not None and owner_id in sibling_user_ids()

    # Main and alts together (mudae_core.main_alt_coop).
    client._alt_capacity_note = _coop.ChangeNote(initial=None)
    client._key_mode_note = _coop.ChangeNote(initial=False)

    def alt_claim_capacity(channel_id=None):
        """Main: ``(label, kind)`` of a running alt of this profile that could take its roll now, or None.

        Live state of each alt only (never a $tu); unknown = not available."""
        if not getattr(client, _coop.ROLL_ON_SETTING, False) or not this_account_is_main():
            return None
        if channel_id is None:
            channel_id = client.target_channel_id
        found = []
        for handle in sibling_links():
            try:
                kind = handle.handoff_capacity(channel_id)
            except Exception:
                kind = None
            found.append((handle.name, kind))
        return _coop.first_capacity(found)

    def alt_claim_counts():
        """Main: does a running alt's claim/$rt count as claim capacity now? Said once per change."""
        if not getattr(client, _coop.ROLL_ON_SETTING, False):
            return False
        alt = alt_claim_capacity()
        if client._alt_capacity_note.update(alt):
            BotLogger.log(_coop.capacity_line(alt), preset_name, "INFO", client)
        return alt is not None

    def note_key_mode_independent():
        """Say once (per change) that key mode lets every account roll on its own."""
        on = _coop.independent_rolling(client.key_mode)
        if client._key_mode_note.update(on) and on:
            BotLogger.log(_coop.KEY_MODE_LINE, preset_name, "INFO", client)
        return on

    def is_own_roll(roll_origin):
        owner_id, owner_name = roll_origin[0], roll_origin[1]
        own_names = {
            str(getattr(client.user, "name", "") or "").casefold(),
            str(getattr(client.user, "display_name", "") or "").casefold(),
        }
        return owner_id == client.user.id or bool(owner_name and owner_name in own_names)

    def roll_card_facts(message):
        """``(name, series, kakera, claim_rank, like_rank)`` of a character roll."""
        embed = message.embeds[0]
        desc = embed.description or ""
        series = desc.splitlines()[0].lower() if desc else ""
        k_val = 0
        m_k = re.search(REGEX_PATTERNS["KAKERA_VALUE"], desc)
        if m_k:
            k_val = int(re.sub(r"[^\d]", "", m_k.group(1)) or 0)
        claims_r, likes_r = parse_mudae_ranks(desc)
        return embed.author.name.strip(), series, k_val, claims_r, likes_r

    def collected_roll_values():
        """Kakera values of the rolls this account keeps for the end of its batch."""
        values = []
        for item in list(getattr(client, "collected_rolls", None) or ()):
            try:
                values.append(roll_card_facts(item)[2])
            except Exception:
                values.append(1 << 30)  # unknown: as before, it blocks
        return values

    async def roll_interest_for_this_account(message):
        """``(wanted, why, kakera)`` with THIS account's own roll rules, as if it rolled it."""
        name, series, k_val, claims_r, likes_r = roll_card_facts(message)
        series_hit = await series_wishlist_matches(message, series, known_self_roll=True)
        wanted, why = _alt_claim.card_interest(
            name=name, wishlist=client.wishlist, avoid_list=client.avoid_list, series_hit=series_hit,
            wished=is_wished_by_self(message, client.user.id),
            claim_rank=claims_r, like_rank=likes_r,
            max_claim_rank=client.max_claim_rank, max_like_rank=client.max_like_rank,
            kakera=k_val, min_kakera=client.current_min_kakera_for_roll_claim,
        )
        return wanted, why, k_val

    def restore_would_take(k_val, why):
        """Would this account's own $rt rules spend $rt on this roll of its own?"""
        return bool(bot_may_use_rt() and can_spend_restore_on_character(
            k_val, restore_min_kakera(), not _alt_claim.is_value_reason(why),
            client.rt_ignore_min_kakera_for_wishlist))

    def is_busy_claiming():
        return bool(getattr(client, "is_claiming", False) or getattr(client, "pending_claim", None) is not None)

    def main_is_lurking():
        reset_at = getattr(client, "next_claim_reset_at_utc", None)
        if reset_at is None or not getattr(client, "lurker_mode", False):
            return False
        seconds_left = max(0.0, (reset_at - datetime.datetime.now(timezone.utc)).total_seconds())
        _, is_lurking = lurker_window_state(
            lurker_mode=client.lurker_mode,
            final_round_only=getattr(client, "lurker_final_round_only", False),
            claim_available=client.claim_right_available,
            claim_reset_minutes=int(seconds_left // 60),
            panic_roll_minutes=panic_lead_minutes(),
            round_minutes=client.roll_interval,
        )
        return bool(is_lurking)

    async def alt_restore_for_main_roll(message, k_val, trusted_why):
        """Taker: may it spend its own $rt on this roll of the profile handed to it? (any direction)

        Only without a claim and only by this account's own $rt settings
        (``_alt_claim.handoff_restore_blocker``, the one ``client_restore_rule``).
        Sets ``client._handoff_rt_reason`` to why not, for the one line the roller logs."""
        client._handoff_rt_reason = ""
        if client.claim_right_available:
            return False
        offer = _alt_roll_board.get(message.id)
        own_roll = getattr(offer, "offerer_key", None) == _account_link_key(client)
        own_wanted, own_why, _ = await roll_interest_for_this_account(message)
        why = _alt_claim.handoff_restore_blocker(
            rt_available=bool(client.rt_available),
            auto_rt_enabled=restore_rule_now()[0],
            rt_only_self_rolls=client.rt_only_self_rolls,
            own_roll=own_roll,
            kakera=k_val, restore_min_kakera=restore_min_kakera(),
            own_wish=bool(own_wanted and not _alt_claim.is_value_reason(own_why)),
            restore_for_wishlist=client.rt_ignore_min_kakera_for_wishlist,
            rt_in_flight=rt_command_in_flight(),
        )
        client._handoff_rt_reason = why or ""
        return why is None

    async def find_own_copy(message_id):
        """This account's own copy of a roll another account saw, waiting briefly for it."""
        waited = 0.0
        while True:
            message = _cached_own_message(client, message_id)
            if message is not None or waited >= _alt_claim.MESSAGE_LOOKUP_SECONDS:
                return message
            await asyncio.sleep(0.1)
            waited += 0.1

    async def wish_claim_landed(message):
        """``(landed, why_not)`` after this account's click on a wish/snipe offer.

        Verified: landed. Someone owns the card now: nobody else can claim it
        (treated as landed). Not verified and the card is still free with its
        claim button: not landed, the next account of the profile tries."""
        outcome = client._claim_outcomes.pop(message.id, None)
        if outcome == ClaimOutcome.SUCCESS:
            return True, ""
        try:
            fresh = await message.channel.fetch_message(message.id)
        except Exception:
            fresh = _cached_own_message(client, message.id) or message
        embed = fresh.embeds[0] if getattr(fresh, "embeds", None) else None
        owner = get_character_owner(embed) if embed is not None else None
        if owner is not None:
            own_names = {str(getattr(client.user, "name", "") or "").casefold(),
                         str(getattr(client.user, "display_name", "") or "").casefold()} - {""}
            return True, ("" if owner.casefold() in own_names else "someone else owns it now")
        if embed is None or not has_claim_option(fresh, embed, client.claim_emojis):
            return True, ""
        return False, "its claim did not land (not confirmed in time)"

    async def judge_alt_roll_for_main(message_id, channel_id, roller_label, card, trusted_why=None):
        """Taker: judge a roll another account of this profile offered; claim it if good.

        Alt to main: the main judges an alt's own roll with the main's rules.
        With ``trusted_why`` set (main to alt, smart mode): the roll is good by
        the roller's own judgement; this account only checks its own claim and
        state. Runs on this account's loop; only here may it claim an offered roll.
        """
        board = _alt_roll_board
        my_key = _account_link_key(client)
        committed = False
        claimed = False
        reason = ""
        try:
            message = await find_own_copy(message_id)
            if message is None or not getattr(message, "embeds", None):
                reason = "this account did not see the roll"
                BotLogger.log(_alt_claim.not_taken_line(card, roller_label, reason), preset_name, "DEBUG", client)
                return
            if getattr(getattr(message, "channel", None), "id", None) != client.target_channel_id:
                reason = "not this account's roll channel"
                BotLogger.log(_alt_claim.not_taken_line(card, roller_label, reason), preset_name, "DEBUG", client)
                return
            embed = message.embeds[0]
            if not is_character_embed(embed) or is_free_event(embed) or not has_claim_option(message, embed, client.claim_emojis):
                reason = "no claim button for this account"
                BotLogger.log(_alt_claim.not_taken_line(card, roller_label, reason), preset_name, "DEBUG", client)
                return
            age = roll_age_seconds(getattr(message, "created_at", None))
            if age is not None and age > CLAIM_WINDOW_SECONDS:
                reason = "its claim window closed"
                BotLogger.log(window_closed_line(card, age), preset_name, "CLAIM", client)
                return
            if trusted_why:
                wanted, why, k_val = True, trusted_why, roll_card_facts(message)[2]
            else:
                wanted, why, k_val = await roll_interest_for_this_account(message)
            if not wanted:
                reason = why
                BotLogger.log(_alt_claim.not_taken_line(card, roller_label, why), preset_name, "DEBUG", client)
                return
            refresh_predicted_claim_and_rt()
            offer = board.get(message_id)
            # Without a claim, a roll of the profile may be taken with this account's
            # own $rt (its own $rt settings decide; free claims were asked first).
            use_restore = await alt_restore_for_main_roll(message, k_val, trusted_why)
            blocker = _alt_claim.claim_blocker(
                ready=True,
                paused=client.is_paused,
                key_limited=key_limit_blocks(client, AREA_OTHER),
                maintenance=is_maintenance_active(),
                inactive_hour=is_inactive_hour(),
                claim_available=client.claim_right_available or use_restore,
                key_mode_kakera_only=is_key_mode_kakera_only(),
                claiming=is_busy_claiming(),
                # Its own roll offered back to itself (smart mode) is judged after its batch.
                # Key mode: every account always rolls, so a running batch does not stop a hand-off,
                # and the rolls this account keeps for the end of its own batch block only when
                # one of them is worth at least this one.
                # A wish or a snipe is claimed mid-batch, as this account's own real-time claim does.
                rolling=bool(board.kind(message_id) in (None, _alt_claim.ROLL_OFFER)
                             and getattr(offer, "offerer_key", None) != my_key and (
                             (getattr(client, "is_actively_rolling", False)
                              and _coop.rolling_blocks_taking(client.key_mode))
                             or _alt_claim.collected_rolls_block(
                                 client.key_mode, collected_roll_values(), k_val)
                             or getattr(client, "_claim_reset_rolls_pending", False))),
                judging_sides=_side_roll_coordinator.handoff_for_main(my_key) is not None,
                lurking=main_is_lurking(),
                why=why,
            )
            if blocker == "has no claim now" and getattr(client, "_handoff_rt_reason", ""):
                blocker = client._handoff_rt_reason  # why its $rt is not used either
            if blocker is None and (_claim_coordinator.is_reserved(message_id) or message_id in client.processed_claim_messages):
                blocker = "someone is already claiming it"
            if blocker is not None:
                reason = blocker
                # The roller logs the one line for this roll (with every taker's reason).
                BotLogger.log(_alt_claim.not_taken_line(card, roller_label, blocker), preset_name, "DEBUG", client)
                return
            if not board.main_commit(message_id, my_key):
                reason = "the roller stopped waiting"
                return
            committed = True
            reason = ""
            BotLogger.log(_alt_claim.taken_line(card, roller_label, why), preset_name, "CLAIM", client)
            if not await snipe_delay_wait(client.snipe_delay):
                reason = "paused before claiming"
                return
            if not client.claim_right_available and not (use_restore and bot_may_use_rt()):
                reason = "the claim is gone"
                return
            if use_restore and not client.claim_right_available:
                # The one hand-off that may spend $rt: the existing $rt-then-claim path
                # (it re-checks this account's $rt minimum and "$rt only on own rolls").
                own_roll = getattr(board.get(message_id), "offerer_key", None) == my_key
                claimed = bool(await claim_character(
                    client, message.channel, message, is_snipe=not own_roll, kakera_value=k_val, allow_rt=True,
                ))
                if claimed:
                    BotLogger.log(_alt_claim.rt_taken_line(card, roller_label), preset_name, "CLAIM", client)
            else:
                if board.kind(message_id) == _alt_claim.WISH_OFFER and getattr(client, "is_actively_rolling", False):
                    # Halt this account's batch for the claim, as its own real-time claim does.
                    client.interrupt_rolling = True
                    client._roll_interrupt_reason = "claim-attempt"
                # Never $rt here: it would send a command the player did not ask for.
                claimed = bool(await claim_character(
                    client, message.channel, message, is_snipe=True, kakera_value=k_val, allow_rt=False,
                ))
            if not claimed:
                reason = "the claim could not be sent"
            elif board.kind(message_id) not in (None, _alt_claim.ROLL_OFFER):
                # A click that did not land lets the next account of the profile try.
                landed, why_not = await wish_claim_landed(message)
                reason = why_not
                if not landed:
                    claimed = False
        except asyncio.CancelledError:
            reason = reason or "stopped"
            raise
        except Exception as e:
            reason = reason or "error: {}".format(e)
            BotLogger.log(f"Alt roll claim error: {e}", preset_name, "ERROR", client)
        finally:
            if committed:
                if claimed:
                    # The click is out: no other account of this app may click it again.
                    _claim_coordinator.mark_completed(message_id)
                board.main_finish(message_id, my_key, claimed, reason)
                if not claimed and reason:
                    BotLogger.log(_alt_claim.not_taken_line(card, roller_label, reason), preset_name, "INFO", client)
            else:
                board.main_pass(message_id, my_key, reason or "not judged")

    client._account_link.judge_alt_roll = judge_alt_roll_for_main

    async def roll_interest_here(message_id):
        """Smart mode: ``(wanted, why)`` for a roll of the profile under this account's own rules, or None."""
        message = await find_own_copy(message_id)
        if message is None or not getattr(message, "embeds", None):
            return None
        if getattr(getattr(message, "channel", None), "id", None) != client.target_channel_id:
            return None
        embed = message.embeds[0]
        if not is_character_embed(embed) or is_free_event(embed) or not has_claim_option(message, embed, client.claim_emojis):
            return None
        wanted, why, _ = await roll_interest_for_this_account(message)
        return bool(wanted), why

    client._account_link.roll_interest = roll_interest_here

    def main_keeps_for_reset():
        """The main saves a missed card for its coming claim reset (Smart Timing / last seconds)."""
        if getattr(client, "is_timing_mode_active", False):
            return True
        reset_at = getattr(client, "next_claim_reset_at_utc", None)
        if reset_at is None:
            return False
        left = (reset_at - datetime.datetime.now(timezone.utc)).total_seconds()
        return 0 < left <= _alt_claim.KEEP_FOR_RESET_SECONDS

    def alt_takers_for_this_main(channel_id):
        """Running alts of this main that may be asked now, in Account Tokens order."""
        takers = []
        reasons = []
        kinds = {}
        for side in sibling_links():
            if side.account_index == 1 or side.channel_id != channel_id:
                continue
            # An alt without a claim may use its own $rt when its own $rt settings allow it.
            kind, reason = side.handoff_claim_kind()
            if kind is None:
                reasons.append(f"{side.label} {reason}")
                BotLogger.log(f"{side.label} cannot take this roll: {reason}.", preset_name, "DEBUG", client)
                continue
            kinds[side.key] = kind
            takers.append(side)
        client._last_alt_precheck_reasons = tuple(reasons)
        # Every free claim before any $rt (Account Tokens order inside each).
        by_key = {side.key: side for side in takers}
        return [by_key[key] for key in _alt_claim.claims_first([side.key for side in takers], kinds)]

    # Across the accounts of the profile, the best roll of a batch goes first.
    def open_good_rolls():
        rolls = getattr(client, "_open_good_rolls", None)
        if rolls is None:
            rolls = client._open_good_rolls = _alt_claim.OpenRolls()
        return rolls

    def handoff_offer_lock():
        lock = getattr(client, "_handoff_offer_lock", None)
        if lock is None:
            lock = client._handoff_offer_lock = asyncio.Lock()
        return lock

    def open_roll_deadline(message):
        """Monotonic time after which no click is started for this roll."""
        age = roll_age_seconds(getattr(message, "created_at", None)) or 0.0
        return _alt_claim.claim_deadline(time.monotonic() - min(age, 60.0))

    def open_roll_claimable(item):
        """Is a roll nobody took yet still free and inside its claim window?"""
        message = (item.get("payload") or (None,))[0]
        if message is None or (item.get("deadline") is not None and time.monotonic() >= item["deadline"]):
            return False
        if _claim_coordinator.is_reserved(message.id) or message.id in client.processed_claim_messages:
            return False
        if _alt_roll_board.state(message.id) in (_alt_claim.CLAIMED, _alt_claim.TAKING, _alt_claim.FAILED):
            return False
        fresh = _cached_own_message(client, message.id) or message
        embed = fresh.embeds[0] if getattr(fresh, "embeds", None) else None
        return bool(embed is not None and get_character_owner(embed) is None
                    and has_claim_option(fresh, embed, client.claim_emojis))

    def keep_roll_open(message, card, why, reason, retry):
        """Nobody took a good roll for a passing reason: offer it again while it can be claimed."""
        rolls = open_good_rolls()
        first = message.id not in rolls
        rolls.note(message.id, card=card, value=roll_card_facts(message)[2],
                   wish=not _alt_claim.is_value_reason(why), deadline=open_roll_deadline(message),
                   payload=(message, card, why))
        if first:
            BotLogger.log(_alt_claim.kept_open_line(card, reason), preset_name, "INFO", client)
        pending = getattr(client, "_open_roll_retries", None)
        if pending is None:
            pending = client._open_roll_retries = set()
        if message.id in pending:
            return
        pending.add(message.id)

        async def again():
            try:
                if not await active_delay(_alt_claim.REOFFER_SECONDS):
                    return
                item = rolls.get(message.id)
                if item is None:
                    return
                if not open_roll_claimable(item):
                    rolls.drop(message.id)
                    return
            finally:
                pending.discard(message.id)
            await retry(message, card, why)

        client.loop.create_task(again())

    async def reoffer_better_open_rolls(message, value, wish, offer):
        """Before a later roll is offered, every better roll of the batch nobody took yet goes first."""
        later_card = message.embeds[0].author.name.strip() if getattr(message, "embeds", None) else "a roll"
        for item in open_good_rolls().better_than(value, wish, now=time.monotonic(), exclude=message.id,
                                                  claimable=open_roll_claimable):
            better, card, why = item["payload"]
            BotLogger.log(_alt_claim.reoffer_line(card, item["value"], later_card, value), preset_name, "INFO", client)
            await offer(better, card, why)

    def main_own_reason(message_id):
        """``("the main", why)``: why the main gave its own roll to the alts (for the one line)."""
        reason = (getattr(client, "_main_handoff_reasons", None) or {}).get(message_id) or "will not claim it"
        prefix = "the main "
        return "the main", reason[len(prefix):] if reason.startswith(prefix) else reason

    def note_handoff_explained(message_id):
        """The hand-off logged the one line for this roll; the roller's own path stays quiet."""
        seen = getattr(client, "_handoff_explained", None)
        if seen is None or len(seen) > 500:
            seen = client._handoff_explained = set()
        seen.add(message_id)

    def handoff_explains(message_id, channel_id=None):
        """Does (or will) the hand-off log the one line for this own roll of this account?"""
        if message_id in (getattr(client, "_handoff_explained", None) or ()):
            return True
        # The main's own rolls are decided for the alts after its own handling (they log the line).
        return bool(this_account_is_main() and alt_handoff_on() and not main_keeps_for_reset() and any(
            handle.account_index != 1 and (channel_id is None or handle.channel_id == channel_id)
            for handle in sibling_links()))

    async def offer_main_rolls_to_alts(items):
        """Main: hand good rolls it will not claim to one alt each, in turn.

        ``items`` = [(message, card, why)]. One roll at a time; a better roll
        of the batch that nobody took yet is offered again first."""
        async with handoff_offer_lock():
            for message, card, why in items:
                await reoffer_better_open_rolls(message, roll_card_facts(message)[2],
                                                not _alt_claim.is_value_reason(why), reoffer_main_roll)
                await offer_one_main_roll(message, card, why)

    async def reoffer_main_roll(message, card, why):
        if not _alt_roll_board.reopen(message.id, _account_link_key(client)):
            open_good_rolls().drop(message.id)
            return
        await offer_one_main_roll(message, card, why)

    async def retry_main_roll(message, card, why):
        async with handoff_offer_lock():
            await reoffer_main_roll(message, card, why)

    async def offer_one_main_roll(message, card, why):
        if _claim_coordinator.is_reserved(message.id) or _alt_roll_board.get(message.id) is not None:
            return
        takers = alt_takers_for_this_main(message.channel.id)
        if not takers:
            reasons = getattr(client, "_last_alt_precheck_reasons", ())
            if any(_alt_claim.is_transient_pass(reason) for reason in reasons):
                keep_roll_open(message, card, why, "no alt can take it now: " + "; ".join(reasons), retry_main_roll)
            else:
                open_good_rolls().drop(message.id)
                note_handoff_explained(message.id)
                BotLogger.log(_alt_claim.nobody_line(
                    card, "the main", [main_own_reason(message.id)] + [(reason, "") for reason in reasons],
                    kakera=roll_card_facts(message)[2]), preset_name, "INFO", client)
            return
        by_key = {side.key: side for side in takers}
        state, taker_key = await _alt_roll_board.offer_in_turn(
            message.id, offerer_key=_account_link_key(client), offerer_label="the main", card=card,
            takers=[side.key for side in takers],
            start=lambda key, m=message, c=card, w=why: by_key[key].start_alt_roll_judge(
                    m.id, m.channel.id, "the main", c, trusted_why=w),
            sleep=active_delay, deadline=open_roll_deadline(message),
        )
        taker = by_key.get(taker_key)
        taker_label = taker.label if taker is not None else "an alt"
        offer = _alt_roll_board.get(message.id)
        reason = getattr(offer, "reason", "") or ""
        if state in (_alt_claim.CLAIMED, _alt_claim.TAKING):
            open_good_rolls().drop(message.id)
            client.processed_claim_messages.add(message.id)
            BotLogger.log(_alt_claim.left_line(card, taker_label), preset_name, "CLAIM", client)
        elif state == _alt_claim.GAVE_UP:
            # The kept-open line says it.
            BotLogger.log(f"{taker_label} did not answer in time about {card}.", preset_name, "DEBUG", client)
            keep_roll_open(message, card, why, "no answer in time", retry_main_roll)
        elif state == _alt_claim.PASSED and _alt_claim.is_transient_pass(reason):
            keep_roll_open(message, card, why, reason, retry_main_roll)
        elif state == _alt_claim.PASSED:
            open_good_rolls().drop(message.id)
            note_handoff_explained(message.id)
            passed = [(by_key[key].label if key in by_key else "an alt", why_not)
                      for key, why_not in _alt_roll_board.passes(message.id)]
            BotLogger.log(_alt_claim.nobody_line(card, "the main", [main_own_reason(message.id)] + passed,
                                                 kakera=roll_card_facts(message)[2]), preset_name, "INFO", client)
        else:
            open_good_rolls().drop(message.id)

    async def main_roll_verdict_for_alts(message):
        """Main: ``(card, why)`` when its own good roll goes to the alts, else None."""
        if not alt_handoff_on() or not this_account_is_main():
            return None
        embed = message.embeds[0] if message.embeds else None
        if embed is None or not is_character_embed(embed) or is_free_event(embed):
            return None
        if not has_claim_option(message, embed, client.claim_emojis) or _claim_coordinator.is_reserved(message.id):
            return None
        if message.id in client.processed_claim_messages or _alt_roll_board.get(message.id) is not None:
            return None
        wanted, why, k_val = await roll_interest_for_this_account(message)
        if not wanted:
            return None
        refresh_predicted_claim_and_rt()
        reason = _alt_claim.main_will_not_claim(
            key_limited=key_limit_blocks(client, AREA_OTHER),
            key_mode_kakera_only=is_key_mode_kakera_only(),
            claim_available=client.claim_right_available,
            # The main spends its own $rt only when no alt of the profile has a free claim.
            restore_usable=bool(restore_would_take(k_val, why) and not sibling_has_free_claim(message.channel.id)),
            keeping_for_reset=main_keeps_for_reset(),
            busy_claiming=is_busy_claiming(),
        )
        if reason is None:
            return None
        main_reasons = getattr(client, "_main_handoff_reasons", None)
        if main_reasons is None or len(main_reasons) > 200:
            main_reasons = client._main_handoff_reasons = {}
        main_reasons[message.id] = reason
        return embed.author.name.strip(), why

    async def offer_own_roll_to_alts(message, roll_origin):
        """Main: its own good roll that it will not or cannot claim goes to an alt."""
        if not alt_handoff_on() or not sibling_links() or not is_own_roll(roll_origin):
            return
        if smart_mode_on():
            if this_account_is_main():
                # Runs beside this message's handling: the main does not wait for it.
                client.loop.create_task(smart_share_own_roll(message))
            return
        verdict = await main_roll_verdict_for_alts(message)
        if verdict is None:
            return
        card, why = verdict
        # Runs beside this message's handling: the main does not wait for it.
        client.loop.create_task(offer_main_rolls_to_alts([(message, card, why)]))

    async def offer_leftover_rolls_to_alts(messages):
        """Main: after its own batch, good rolls it passed on (its claim is spent) go to the alts.

        Smart mode: after its batch, any account's rolls it did not claim are decided for the profile."""
        if not sibling_links():
            return
        if smart_mode_on():
            client.loop.create_task(smart_share_leftovers(list(messages or ())))
            return
        if not this_account_is_main():
            return
        items = []
        for message in list(messages or ()):
            try:
                verdict = await main_roll_verdict_for_alts(message)
            except Exception:
                verdict = None
            if verdict is not None:
                items.append((message, verdict[0], verdict[1]))
        if items:
            client.loop.create_task(offer_main_rolls_to_alts(items))

    async def smart_share_leftovers(messages):
        for message in messages:
            try:
                await smart_share_own_roll(message, after_batch=True)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                BotLogger.log(f"Smart hand-off error: {e}", preset_name, "ERROR", client)

    async def reoffer_smart_roll(message, card, why):
        """Smart mode: offer a roll nobody took yet again (its window is still open)."""
        if not _alt_roll_board.reopen(message.id, _account_link_key(client)):
            open_good_rolls().drop(message.id)
            return
        fresh = _cached_own_message(client, message.id) or message
        left = await smart_share_own_roll(fresh, after_batch=True)
        if (left is not True and not _claim_coordinator.is_reserved(message.id)
                and message.id not in client.processed_claim_messages
                and _alt_roll_board.get(message.id) is None):
            # Nobody else is asked: this account's own rules (it may claim it itself).
            await handle_mudae_messages(client, message.channel, [fresh], False, False, own_rolls=False)

    async def smart_share_own_roll(message, *, after_batch=False, background=False, exclude=()):
        """Smart mode: exactly one account of the profile claims this account's own roll.

        Each account judges with its OWN rules (``roll_interest``) and live claim
        state; ``_alt_claim.smart_ranking`` orders who is asked on the board
        (one click, the existing judge). Returns True when this account must
        leave the card, None when it follows its own rules.
        ``after_batch``: called with the leftovers of its finished batch.
        ``background`` (key mode): the wait runs beside this account's handling.
        ``exclude`` (older modes): accounts already asked (the main), never asked
        again; the others of the profile take what nobody else can.
        """
        link = client._account_link
        if _side_roll_coordinator.handoff_for_side(link.key) is not None:
            return None  # rolls made for the main follow the side-roll hand-off
        embed = message.embeds[0] if getattr(message, "embeds", None) else None
        if embed is None or not is_character_embed(embed) or is_free_event(embed):
            return None
        if get_character_owner(embed) is not None or not has_claim_option(message, embed, client.claim_emojis):
            return None
        if (_claim_coordinator.is_reserved(message.id) or message.id in client.processed_claim_messages
                or _alt_roll_board.get(message.id) is not None):
            return None
        channel_id = message.channel.id
        others = [handle for handle in sibling_links() if handle.channel_id == channel_id]
        if not others:
            return None
        card = embed.author.name.strip()
        own_wanted, own_why, k_val = await roll_interest_for_this_account(message)
        refresh_predicted_claim_and_rt()
        if own_wanted and this_account_is_main() and main_keeps_for_reset():
            return None  # the main saves it for its coming claim reset (as before)
        # A better roll of this batch that nobody took yet is offered again first.
        await reoffer_better_open_rolls(message, k_val, bool(own_wanted and not _alt_claim.is_value_reason(own_why)),
                                        reoffer_smart_roll)
        if (_claim_coordinator.is_reserved(message.id) or message.id in client.processed_claim_messages
                or _alt_roll_board.get(message.id) is not None):
            return None
        refresh_predicted_claim_and_rt()
        # Busy sending a claim for a better roll: its claim is spoken for.
        own_busy = is_busy_claiming()
        own_rt_blocker = _alt_claim.handoff_restore_blocker(
            rt_available=bool(client.rt_available), auto_rt_enabled=restore_rule_now()[0],
            rt_only_self_rolls=client.rt_only_self_rolls, own_roll=True, kakera=k_val,
            restore_min_kakera=restore_min_kakera(),
            own_wish=bool(own_wanted and not _alt_claim.is_value_reason(own_why)),
            restore_for_wishlist=client.rt_ignore_min_kakera_for_wishlist, rt_in_flight=rt_command_in_flight())
        own_blocked = (client.is_paused or key_limit_blocks(client, AREA_OTHER) or is_key_mode_kakera_only()
                       or is_maintenance_active() or is_inactive_hour() or own_busy)
        own_open = not own_blocked and bool(
            client.claim_right_available or (own_wanted and own_rt_blocker is None))
        if own_open:
            own_reason = None
        elif client.is_paused or key_limit_blocks(client, AREA_OTHER):
            own_reason = "is paused"
        elif is_key_mode_kakera_only():
            own_reason = "takes kakera only (no claim and no $rt)"
        elif is_maintenance_active() or is_inactive_hour():
            own_reason = "is resting (maintenance or inactive hours)"
        elif own_busy:
            own_reason = "is busy claiming"
        elif not own_wanted:
            own_reason = "has no claim now"
        else:
            own_reason = own_rt_blocker or "has no claim now"
        accounts = sorted([link, *others], key=lambda handle: handle.account_index)
        main_handle = next((handle for handle in accounts if handle.account_index == 1), None)
        exclude = dict(exclude) if isinstance(exclude, dict) else {key: "was asked already" for key in (exclude or ())}
        answers = await asyncio.gather(
            *(handle.ask_roll_interest(message.id, channel_id, timeout=_alt_claim.MESSAGE_LOOKUP_SECONDS + 1.5)
              for handle in others),
            return_exceptions=True)
        labels = {link.key: link.label}
        good = {link.key: bool(own_wanted)}
        whys = {link.key: own_why}
        can = {link.key: own_open}
        # Every free claim of the profile comes before any $rt.
        restore_only = set() if (client.claim_right_available or not own_open) else {link.key}
        reasons = {link.key: own_reason}
        busy_reasons = ["is busy claiming"] if own_busy else []
        for handle, answer in zip(others, answers):
            labels[handle.key] = handle.label
            if isinstance(answer, tuple) and len(answer) == 2:
                good[handle.key], whys[handle.key] = bool(answer[0]), answer[1]
            else:
                good[handle.key] = False
            if handle.key in exclude:
                kind, precheck = None, exclude[handle.key] or "was asked already"
            else:
                try:
                    kind, precheck = handle.handoff_claim_kind()
                except Exception:
                    kind, precheck = None, "is not connected"
            can[handle.key] = kind is not None
            reasons[handle.key] = precheck
            if kind == _alt_claim.RESTORE:
                restore_only.add(handle.key)
            if precheck is not None and _alt_claim.is_transient_pass(precheck):
                busy_reasons.append(f"{labels[handle.key]} {precheck}")
        ranking = _alt_claim.smart_ranking(roller=link.key, order=[handle.key for handle in accounts],
                                           good=good, can_claim=can, restore_only=restore_only,
                                           main_key=getattr(main_handle, "key", None))
        first_why = next((whys.get(handle.key) for handle in accounts if good.get(handle.key)), "") or "good roll"
        if not ranking:
            if any(good.values()) and busy_reasons:
                keep_roll_open(message, card, first_why, "; ".join(busy_reasons), reoffer_smart_roll)
            elif any(good.values()):
                open_good_rolls().drop(message.id)
                note_handoff_explained(message.id)
                BotLogger.log(_alt_claim.nobody_line(
                    card, labels[link.key], [(labels[handle.key], reasons.get(handle.key)) for handle in accounts],
                    kakera=k_val), preset_name, "INFO", client)
            return None
        if ranking[0] == link.key and good[link.key]:
            return None  # its own good roll, and it can claim it: its own rules
        takers = []
        for key in ranking:
            if key == link.key:
                if good[link.key]:
                    break  # the others first; if they all pass, its own rules
                if (not after_batch and getattr(client, "is_actively_rolling", False)
                        and _coop.rolling_blocks_taking(client.key_mode)):
                    # Mid-batch: the accounts before it are asked now; with none, it is
                    # decided again with its batch's leftovers.
                    break
            takers.append(key)
        if not takers:
            return None
        by_key = {handle.key: handle for handle in accounts}
        roller_label = labels[link.key]

        def start(key):
            why = whys.get(key) if good.get(key) else first_why
            return by_key[key].start_alt_roll_judge(message.id, channel_id, roller_label, card, trusted_why=why or first_why)

        async def run():
            state, taker_key = await _alt_roll_board.offer_in_turn(
                message.id, offerer_key=link.key, offerer_label=roller_label, card=card, takers=takers,
                start=start, sleep=active_delay, candidates=[handle.key for handle in others],
                deadline=open_roll_deadline(message),
            )
            taker_label = labels.get(taker_key) or "an account"
            if state in (_alt_claim.CLAIMED, _alt_claim.TAKING):
                open_good_rolls().drop(message.id)
                client.processed_claim_messages.add(message.id)
                if state == _alt_claim.CLAIMED:
                    reason = _alt_claim.smart_reason(taker_key, roller=link.key, good=good, can_claim=can, labels=labels)
                    BotLogger.log(_alt_claim.smart_line(card, roller_label, taker_label, reason), preset_name, "CLAIM", client)
                if taker_key != link.key:
                    BotLogger.log(_alt_claim.left_line(card, taker_label), preset_name, "CLAIM", client)
                return True
            offer = _alt_roll_board.get(message.id)
            reason = getattr(offer, "reason", "") or ""
            if state == _alt_claim.GAVE_UP:
                # The kept-open line says it.
                BotLogger.log(f"{taker_label} did not answer in time about {card}.", preset_name, "DEBUG", client)
                keep_roll_open(message, card, first_why, "no answer in time", reoffer_smart_roll)
            elif state == _alt_claim.FAILED:
                open_good_rolls().drop(message.id)
                # The taker logs why.
                BotLogger.log(f"{taker_label} could not claim {card}; nobody else tries.", preset_name, "DEBUG", client)
            elif state == _alt_claim.PASSED and (_alt_claim.is_transient_pass(reason) or busy_reasons):
                keep_roll_open(message, card, first_why, reason or "; ".join(busy_reasons), reoffer_smart_roll)
            elif state == _alt_claim.PASSED and good.get(link.key) and can.get(link.key):
                open_good_rolls().drop(message.id)
                BotLogger.log(f"nobody else of this profile took {card}; {roller_label} follows its own rules.",
                              preset_name, "DEBUG", client)
            elif state == _alt_claim.PASSED:
                open_good_rolls().drop(message.id)
                note_handoff_explained(message.id)
                passed = [(labels.get(key) or "an account", why_not)
                          for key, why_not in _alt_roll_board.passes(message.id)]
                BotLogger.log(_alt_claim.nobody_line(card, roller_label, passed or [(taker_label, reason)],
                                                     kakera=k_val), preset_name, "INFO", client)
            return False

        if not background:
            return await run()

        async def run_beside():
            # Key mode: when nobody took it and it is good for this account, its own rules afterwards
            # (its claim paths skipped the card while the offer was open).
            try:
                left = await run()
                if left is False and own_wanted and not _claim_coordinator.is_reserved(message.id):
                    fresh = _cached_own_message(client, message.id) or message
                    await handle_mudae_messages(client, message.channel, [fresh], False, False, own_rolls=False)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                BotLogger.log(f"Alt hand-off error: {e}", preset_name, "ERROR", client)

        client.loop.create_task(run_beside())
        return None

    async def alt_would_claim_own_roll(message, claim_first=True):
        """Alt: would this account claim its own roll under its own rules right now?

        ``claim_first``: with only its $rt, not while another account of the
        profile in this channel has a free claim (a claim before any $rt)."""
        wanted, why, k_val = await roll_interest_for_this_account(message)
        if not wanted:
            return False
        if client.is_paused or key_limit_blocks(client, AREA_OTHER) or is_key_mode_kakera_only():
            return False
        if client.claim_right_available:
            return True
        return _alt_claim.roller_keeps(
            good=True, kind=_alt_claim.RESTORE if restore_would_take(k_val, why) else None,
            other_has_claim=bool(claim_first and sibling_has_free_claim(message.channel.id)))

    def sibling_has_free_claim(channel_id, exclude=()):
        """Does another running account of this profile in this channel have a free claim now?"""
        for handle in sibling_links():
            if handle.key in exclude or handle.channel_id != channel_id:
                continue
            try:
                if handle.handoff_claim_kind()[0] == _alt_claim.CLAIM:
                    return True
            except Exception:
                continue
        return False

    def claim_held_elsewhere(message_id):
        """Is this card being claimed, or decided for the profile, by another account? (own paths leave it)"""
        return bool(_claim_coordinator.is_reserved(message_id)
                    or _alt_roll_board.blocks_claim(message_id, _account_link_key(client)))

    def running_profile_links():
        """Every running account of this profile (this one too): the main first, then the alts in order."""
        link = getattr(client, "_account_link", None)
        return _profile_accounts.accounts(link.group) if link is not None else []

    def main_runs_in_channel(user_id, channel_id):
        """Does the account with this Discord id run in this profile, in this channel?"""
        return any(getattr(handle, "user_id", None) == user_id and handle.channel_id == channel_id
                   for handle in running_profile_links())

    async def share_profile_card(message, roll_origin):
        """Exactly one account of the profile claims a card wished by any of its
        accounts (whoever rolled it: an account of the profile, another player, a spawn),
        and another player's roll that meets the snipe settings of two or more accounts.

        Order for a wish (``_alt_claim.wish_ranking``): the wisher with a free claim,
        the wisher with its own $rt (its $rt settings), any other account with a free
        claim, any other account whose $rt rules allow. A wish ignores "Minimum Value
        to Claim". A click that does not land lets the next account try, inside the
        claim window (``offer_in_turn(kind=...)``). The same board as the roll
        hand-off: while the offer is open every other claim path of the profile
        leaves the card. Returns True when the profile's board decides this card."""
        link = getattr(client, "_account_link", None)
        if link is None or not getattr(message, "embeds", None):
            return False
        if _side_roll_coordinator.handoff_for_side(link.key) is not None:
            return False  # rolling for a main: that flow decides its rolls
        if _alt_roll_board.get(message.id) is not None:
            return True
        embed = message.embeds[0]
        if (not is_character_embed(embed) or is_free_event(embed) or get_character_owner(embed) is not None
                or not has_claim_option(message, embed, client.claim_emojis)):
            return False
        if _claim_coordinator.is_reserved(message.id) or message.id in client.processed_claim_messages:
            return False
        channel_id = message.channel.id
        if link.channel_id != channel_id:
            return False
        accounts = [handle for handle in running_profile_links() if handle.channel_id == channel_id]
        if len(accounts) < 2:
            return False
        order = [handle.key for handle in accounts]
        by_key = {handle.key: handle for handle in accounts}
        by_user = {handle.user_id: handle.key for handle in accounts if handle.user_id is not None}
        owner_id, owner_name = tuple(roll_origin or (None, None))[:2]
        roller_key = by_user.get(owner_id)
        if roller_key is None and owner_name:
            for handle in accounts:
                user = getattr(handle.client, "user", None)
                names = {str(getattr(user, "name", "") or "").casefold(),
                         str(getattr(user, "display_name", "") or "").casefold()} - {""}
                if str(owner_name).casefold() in names:
                    roller_key = handle.key
                    break
        card = embed.author.name.strip()
        name_key = card.casefold()
        k_val = roll_card_facts(message)[2]
        labels = {handle.key: handle.label for handle in accounts}
        avoided = {handle.key for handle in accounts
                   if name_key in {str(item).casefold() for item in (getattr(handle.client, "avoid_list", None) or ())}}
        wishers = {by_user[user_id] for user_id in profile_wish_user_ids(message, by_user)}
        for handle in accounts:
            wishlist = {str(item).casefold() for item in (getattr(handle.client, "wishlist", None) or ())}
            # A name on the app's wishlist counts on another player's roll only with Snipe Mode on.
            if name_key in wishlist and (roller_key is not None or getattr(handle.client, "snipe_mode", False)):
                wishers.add(handle.key)
        wishers -= avoided
        kinds, reasons = {}, {}
        for handle in accounts:
            if handle.key in avoided:
                kinds[handle.key], reasons[handle.key] = None, "has it on its avoid list"
                continue
            try:
                kinds[handle.key], reasons[handle.key] = handle.handoff_claim_kind(
                    own_roll=handle.key == roller_key, rolling_blocks=False)
            except Exception:
                kinds[handle.key], reasons[handle.key] = None, "is not connected"
        roller_label = labels.get(roller_key) or "another player"
        wished_by = " and ".join(labels[key] for key in order if key in wishers)
        if wishers:
            kind = _alt_claim.WISH_OFFER
            ranking = _alt_claim.wish_ranking(order, wishers, kinds)
            why = "wished by {}".format(wished_by)
        elif roller_key is None:
            eligible = set()
            for handle in accounts:
                other = handle.client
                if (handle.key not in avoided and getattr(other, "kakera_snipe_mode_active", False)
                        and k_val >= int(getattr(other, "kakera_snipe_threshold", 0) or 0)
                        and snipe_owner_allowed(owner_id, owner_name, getattr(other, "character_snipe_targets", ()),
                                                getattr(other, "snipe_ignore_users", ()))):
                    eligible.add(handle.key)
            if len(eligible) < 2:
                return False  # one account at most may snipe it: its own snipe path, as before
            kind = _alt_claim.SNIPE_OFFER
            ranking = _alt_claim.snipe_ranking(order, eligible, kinds)
            why = "snipe, {} ka".format(k_val)
        else:
            return False  # a roll of the profile, not wished: the roll hand-off decides it
        if not ranking:
            if kind == _alt_claim.WISH_OFFER and _first_profile_card_line(message.id):
                BotLogger.log(_alt_claim.nobody_line(
                    card, roller_label, [(labels[key], reasons.get(key) or "cannot claim now") for key in order],
                    kakera=k_val, wished_by=wished_by), preset_name, "INFO", client)
            return False
        deadline = open_roll_deadline(message)

        def start(key):
            return by_key[key].start_alt_roll_judge(message.id, channel_id, roller_label, card, trusted_why=why)

        async def run():
            state, taker_key = await _alt_roll_board.offer_in_turn(
                message.id, offerer_key=link.key, offerer_label=roller_label, card=card, takers=ranking,
                start=start, sleep=active_delay, candidates=order, deadline=deadline, kind=kind)
            if state is None:
                return  # another account of the profile opened this card's offer first
            taker = by_key.get(taker_key)
            taker_label = labels.get(taker_key) or "an account"
            offer = _alt_roll_board.get(message.id)
            if state in (_alt_claim.CLAIMED, _alt_claim.TAKING):
                client.processed_claim_messages.add(message.id)
                note = getattr(offer, "reason", "") or ""
                if state == _alt_claim.CLAIMED and not note:
                    line = (_alt_claim.wish_taken_line(card, roller_label, wished_by, taker_label)
                            if kind == _alt_claim.WISH_OFFER
                            else _alt_claim.smart_line(card, roller_label, taker_label, why))
                    BotLogger.log(line, preset_name, "CLAIM", taker.client if taker is not None else client)
                elif note:
                    BotLogger.log(f"{card}: {taker_label} clicked it, but {note}.", preset_name, "INFO", client)
                return
            passed = [(labels.get(key) or "an account", text) for key, text in _alt_roll_board.passes(message.id)]
            if state == _alt_claim.FAILED and offer is not None:
                passed.append((taker_label, getattr(offer, "reason", "") or "its claim did not land"))
            asked = set(getattr(offer, "asked", None) or ())
            passed += [(labels[key], reasons.get(key) or "cannot claim now") for key in order if key not in asked]
            if _first_profile_card_line(message.id):
                BotLogger.log(_alt_claim.nobody_line(card, roller_label, passed, kakera=k_val,
                                                     wished_by=wished_by if kind == _alt_claim.WISH_OFFER else None),
                              preset_name, "INFO" if kind == _alt_claim.WISH_OFFER else "DEBUG", client)

        async def run_logged():
            try:
                await run()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                BotLogger.log(f"Wish hand-off error: {e}", preset_name, "ERROR", client)

        client.loop.create_task(run_logged())
        await asyncio.sleep(0)  # the offer is open before this account's own claim paths run
        return _alt_roll_board.get(message.id) is not None

    async def share_with_other_alts(message, background, exclude):
        """Older modes: a good alt roll that neither this alt nor the main takes goes
        to another account of the profile with a claim (alt to alt), else one $rt.

        ``exclude`` = {key: why} of the accounts not asked again (the main)."""
        link = client._account_link
        if _alt_roll_board.get(message.id) is not None and not _alt_roll_board.reopen(message.id, link.key):
            return None
        fresh = _cached_own_message(client, message.id) or message
        return await smart_share_own_roll(fresh, background=background, exclude=exclude)

    async def offer_own_roll_to_main(message, roll_origin, background=False):
        """Alt: offer its own roll to the main; True when the alt must leave it.

        Returns None when nothing was offered (the alt goes on exactly as before).
        ``background`` (key mode): the offer is opened here, before this
        account's own claim paths run; the wait for the main runs beside them
        and None is returned at once.
        """
        if not (smart_mode_on() or alt_handoff_on() or getattr(client, _alt_claim.SETTING, False)) or this_account_is_main():
            return None  # (alt to alt with either switch on)
        if not is_own_roll(roll_origin) or _side_roll_coordinator.handoff_for_side(_account_link_key(client)) is not None:
            return None
        embed = message.embeds[0]
        if is_free_event(embed) or not has_claim_option(message, embed, client.claim_emojis):
            return None
        if _claim_coordinator.is_reserved(message.id):
            return None
        main_link = _profile_accounts.main_of(client._account_link)
        card = embed.author.name.strip()
        if smart_mode_on():
            # One decision for the whole profile (main, this alt, the other alts), even
            # without a running main in this channel (alt to alt).
            return await smart_share_own_roll(message, background=background)
        alt_wants = await alt_would_claim_own_roll(message)
        if main_link is None or main_link.channel_id != message.channel.id:
            main_reason = "is not running" if main_link is None else "does not roll in this channel"
        elif not getattr(client, _alt_claim.SETTING, False):
            main_reason = "does not take alt rolls (Main claims good rolls made by its alts is off)"
        elif not _alt_claim.main_should_be_asked(client.main_claims_alt_rolls_mode, alt_wants):
            return None
        else:
            main_kind, main_why = main_link.handoff_claim_kind()
            main_reason = _alt_claim.main_kind_for_alt_roll(
                main_kind, main_why, others_have_claim=bool(
                    client.claim_right_available or sibling_has_free_claim(message.channel.id, exclude={main_link.key})))
        if main_reason:
            BotLogger.log(f"Main {main_reason}; no hand-off of {card} to the main.", preset_name, "DEBUG", client)
            if alt_wants:
                return None  # the alt claims it by its own rules
            # Another alt with a claim takes it (else one $rt), so it is not lost.
            return await share_with_other_alts(
                message, background, {main_link.key: main_reason} if main_link is not None else {})
        link = client._account_link
        if _alt_roll_board.open(message.id, main_key=main_link.key, alt_key=link.key, alt_label=link.label,
                                card=card) is None:
            return None
        try:
            started = main_link.start_alt_roll_judge(message.id, message.channel.id, link.label, card)
        except Exception:
            started = False
        if not started:
            _alt_roll_board.alt_give_up(message.id, link.key)
            return None
        if background:
            client.loop.create_task(finish_offer_to_main_beside(message, card, alt_wants))
            return None
        left = await finish_offer_to_main(message, card)
        state = _alt_roll_board.state(message.id)
        if left is False and _alt_claim.fallback_to_alts(state, roller_keeps_it=alt_wants):
            return await share_with_other_alts(message, False, {main_link.key: main_pass_reason(message.id)})
        return left

    def main_pass_reason(message_id):
        passes = _alt_roll_board.passes(message_id)
        if passes:
            return passes[-1][1] or "passed"
        return "did not answer in time" if _alt_roll_board.state(message_id) == _alt_claim.GAVE_UP else "passed"

    async def finish_offer_to_main(message, card):
        """Alt: wait for the main's answer on an open offer; True when the alt must leave the card."""
        link = client._account_link
        state = await _alt_roll_board.wait_for_main(message.id, link.key, sleep=active_delay)
        if state in (_alt_claim.CLAIMED, _alt_claim.TAKING):
            client.processed_claim_messages.add(message.id)
            if state == _alt_claim.CLAIMED:
                BotLogger.log(_alt_claim.left_line(card), preset_name, "CLAIM", client)
            else:
                BotLogger.log(f"left {card} for the main (the main is still claiming it)", preset_name, "WARN", client)
            return True
        if state == _alt_claim.GAVE_UP:
            BotLogger.log(f"the main did not answer in time about {card}; following the alt's own rules.", preset_name, "INFO", client)
        elif state == _alt_claim.FAILED:
            BotLogger.log(f"the main could not claim {card}; following the alt's own rules.", preset_name, "INFO", client)
        elif state == _alt_claim.PASSED:
            reason = getattr(_alt_roll_board.get(message.id), "reason", "") or ""
            BotLogger.log(_alt_claim.not_taken_line(card, link.label, "the main passed"
                          + (" (" + reason + ")" if reason else "") + "; following the alt's own rules"),
                          preset_name, "DEBUG", client)
        return False

    async def finish_offer_to_main_beside(message, card, alt_wanted):
        """Alt, key mode: the wait for the main runs beside the alt's own handling.

        When the main passes, the alt claims the card by its own rules afterwards
        (its claim paths skipped the card while the offer was open)."""
        try:
            left = await finish_offer_to_main(message, card)
            state = _alt_roll_board.state(message.id)
            if left is False and _alt_claim.fallback_to_alts(state, roller_keeps_it=alt_wanted):
                # Another alt with a claim takes it (else one $rt), so it is not lost.
                main_link = _profile_accounts.main_of(client._account_link)
                left = await share_with_other_alts(
                    message, False, {main_link.key: main_pass_reason(message.id)} if main_link is not None else {})
            if (left is not True and not _claim_coordinator.is_reserved(message.id)
                    and message.id not in client.processed_claim_messages
                    and not _alt_roll_board.blocks_claim(message.id, _account_link_key(client))
                    and (alt_wanted or await alt_would_claim_own_roll(message, claim_first=False))):
                fresh = _cached_own_message(client, message.id) or message
                await handle_mudae_messages(client, message.channel, [fresh], False, False, own_rolls=False)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            BotLogger.log(f"Alt hand-off error: {e}", preset_name, "ERROR", client)

    # ------------------------------------------------------------------
    # Main and alts take each other's kakera (mudae_core.main_alt_coop)
    # ------------------------------------------------------------------
    def schedule_kakera_share(message):
        """Roller: after its own kakera decision on its own roll, offer what it left."""
        if not getattr(client, _coop.SHARE_KAKERA_SETTING, False):
            return
        if not getattr(message, "components", None) or not getattr(message, "embeds", None):
            return
        client.loop.create_task(share_left_kakera(message))

    async def share_left_kakera(message):
        """Roller: each kakera button it did not take goes to ONE other account of the profile."""
        try:
            link = client._account_link
            fresh = _cached_own_message(client, message.id) or message
            buttons = []
            for row_index, component in enumerate(getattr(fresh, "components", None) or ()):
                for child_index, button in enumerate(getattr(component, "children", ()) or ()):
                    name = str(getattr(getattr(button, "emoji", None), "name", "") or "")
                    buttons.append(((row_index, child_index), name, bool(getattr(button, "disabled", False)),
                                    is_character_sphere_emoji(name)))
            ledger = client.kakera_interaction_ledger
            left = _coop.left_kakera_buttons(
                buttons, lambda position, name: ledger.is_claimed(kakera_interaction_key(message.id, position, name)))
            if not left:
                return
            roller_label = link.label
            embed = fresh.embeds[0] if getattr(fresh, "embeds", None) else None
            character = ((embed.author.name if embed is not None and embed.author else "") or "a roll").strip()
            for position, name in left:
                takers = []
                for handle in sibling_links():
                    reason = handle.kakera_share_precheck(message.channel.id)
                    if reason:
                        BotLogger.log(f"{handle.name} is not asked about {name}: {reason}.", preset_name, "DEBUG", client)
                        continue
                    takers.append(handle)
                if not takers:
                    continue
                by_key = {handle.key: handle for handle in takers}
                board_key = (message.id, position[0], position[1], name)
                state, taker_key = await _kakera_share_board.offer_in_turn(
                    board_key, offerer_key=link.key, offerer_label=roller_label, card=name,
                    takers=[handle.key for handle in takers],
                    start=lambda key, b=board_key, p=position, n=name: by_key[key].start_kakera_share_judge(
                        b, message.id, message.channel.id, p, n, roller_label),
                    sleep=active_delay,
                )
                taker = by_key.get(taker_key)
                taker_label = taker.name if taker is not None else "another account"
                if state in (_alt_claim.CLAIMED, _alt_claim.TAKING):
                    BotLogger.log(f"left kakera {name} on {character} for {taker_label}", preset_name, "DEBUG", client)
                elif state == _alt_claim.GAVE_UP:
                    BotLogger.log(f"{taker_label} did not answer in time about kakera {name}; nobody else tries.",
                                  preset_name, "DEBUG", client)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            BotLogger.log(f"Kakera share error: {e}", preset_name, "ERROR", client)

    async def judge_kakera_share(board_key, message_id, channel_id, position, emoji_name, roller_label):
        """Taker: take one kakera button a sibling left, by THIS account's own lists and power.

        Runs on this account's loop. Never sends $dk for it (its power must
        already allow the click); clicks through the normal kakera helper after
        its kakera reaction delay."""
        board = _kakera_share_board
        my_key = _account_link_key(client)
        committed = False
        clicked = False
        reason = ""
        try:
            message = await find_own_copy(message_id)
            if message is None or not getattr(message, "embeds", None):
                reason = "this account did not see the roll"
                return
            button = find_refreshed_component_button(
                getattr(message, "components", None), custom_id=None, position=position, emoji_name=emoji_name)
            interaction_key = kakera_interaction_key(message_id, position, emoji_name)
            details = None
            power_known = power_ok = True
            if button is not None:
                details = kakera_click_details(message, button, is_snipe=True)
                if details is not None and details[0] > 0:
                    power_known = get_current_dk_power() is not None
                    power_ok = bool(power_known and await prepare_kakera_click(
                        message, button, is_snipe=True, allow_refill=False) is not None)
            blocker = _coop.kakera_share_blocker(
                ready=True,
                option_on=bool(getattr(client, _coop.SHARE_KAKERA_SETTING, False)),
                paused=client.is_paused,
                key_limited=key_limit_blocks(client, AREA_OTHER),
                maintenance=is_maintenance_active(),
                inactive_hour=is_inactive_hour(),
                same_channel=getattr(getattr(message, "channel", None), "id", None) == client.target_channel_id,
                button_found=button is not None and not getattr(button, "disabled", False),
                eligible=details is not None,
                already_has=client.kakera_interaction_ledger.is_claimed(interaction_key),
                power_known=power_known,
                power_ok=power_ok,
            )
            if blocker is not None:
                reason = blocker
                BotLogger.log(f"not taking kakera {emoji_name} on {_alt_claim.roller_label_for(roller_label)}'s roll: {blocker}",
                              preset_name, "DEBUG", client)
                return
            if not board.main_commit(board_key, my_key):
                reason = "the roller stopped waiting"
                return
            committed = True
            remember_kakera_snipe_event(message_id)
            delay = client.kakera_reaction_snipe_delay_value
            if delay > 0 and not await active_delay(delay + random.uniform(0.05, 0.25)):
                reason = "paused before clicking"
                return
            embed = message.embeds[0]
            character = (embed.author.name if embed.author else "Unknown").strip()
            async with get_kakera_action_lock():
                clicked = bool(await click_kakera_with_confirmation(
                    message.channel, message, button, custom_id=getattr(button, "custom_id", None),
                    position=position, emoji_name=emoji_name, character_name=character, is_snipe=True,
                ))
            if clicked:
                client._last_kakera_click_ts = time.time()
                BotLogger.log(_coop.kakera_taken_line(emoji_name, roller_label), preset_name, "KAKERA", client)
            else:
                reason = "the click did not go through"
        except asyncio.CancelledError:
            reason = reason or "stopped"
            raise
        except Exception as e:
            reason = reason or "error: {}".format(e)
            BotLogger.log(f"Kakera share error: {e}", preset_name, "ERROR", client)
        finally:
            if committed:
                board.main_finish(board_key, my_key, clicked, reason)
            else:
                board.main_pass(board_key, my_key, reason or "not judged")

    client._account_link.judge_kakera_share = judge_kakera_share

    async def handle_mudae_messages(client, channel, mudae_messages, ignore_limit_param, key_mode_only_kakera_param,
                                    own_rolls=True):
        char_claims = []
        wl_claims = []
        min_kak_post = 0 if ignore_limit_param else client.min_kakera

        attempted = set()

        async def claim_best_collected(ordered):
            for index, (m_c, n, v, _) in enumerate(ordered):
                if await claim_refreshed_candidate(channel, m_c, v):
                    attempted.add(n)
                    remember_claim_fallbacks(m_c.id, channel, ordered[index + 1:])
                    return m_c.id
                if not client.claim_right_available:
                    break
            return -1

        for msg in mudae_messages:
            if not msg.embeds: continue
            embed = msg.embeds[0]
            if not is_character_embed(embed): continue

            has_claim = is_free_event(embed) or has_claim_option(msg, embed, client.claim_emojis)
            if not has_claim:
                continue

            c_name = embed.author.name.lower()
            roll_age = roll_age_seconds(getattr(msg, "created_at", None))
            if roll_age is not None and roll_age > CLAIM_WINDOW_SECONDS:
                BotLogger.log(window_closed_line(embed.author.name.strip(), roll_age), preset_name, "CLAIM", client)
                continue
            if is_free_event(embed):
                if client.auto_free_claim_enabled:
                    BotLogger.log(f"Detected free event card: {c_name}", preset_name, "CLAIM")
                    await claim_character(client, channel, msg, is_free_claim=True)
                continue

            k_v = 0
            m_k = re.search(REGEX_PATTERNS["KAKERA_VALUE"], embed.description or "")
            if m_k: k_v = int(re.sub(r"[^\d]", "", m_k.group(1)))

            description_lines = (embed.description or "").splitlines()
            series = description_lines[0].lower() if description_lines else ""
            claims_r, likes_r = parse_mudae_ranks(embed.description or "")
            is_ranked = (client.max_claim_rank > 0 and 0 < claims_r <= client.max_claim_rank) or (client.max_like_rank > 0 and 0 < likes_r <= client.max_like_rank)
            is_series_wl = await series_wishlist_matches(msg, series)
            is_wl = c_name in client.wishlist or is_series_wl or is_wished_by_self(msg, client.user.id) or is_ranked
            is_avoided = c_name in client.avoid_list

            if is_wl and not is_avoided: wl_claims.append((msg, c_name, k_v, series))
            elif (k_v >= min_kak_post or valuable_rt_wants(k_v)) and not is_avoided: char_claims.append((msg, c_name, k_v, series))

        # Filter claims to exclude messages already claimed/in progress globally
        wl_claims = _claim_coordinator.filter_available(wl_claims)
        char_claims = _claim_coordinator.filter_available(char_claims)
        # A roll offered to another account of this profile is claimed only through that offer.
        own_key = _account_link_key(client)
        for item in wl_claims + char_claims:
            if _alt_roll_board.blocks_claim(item[0].id, own_key):
                BotLogger.log(f"Not claiming {item[1]} here: it is offered to another account of this profile.",
                              preset_name, "DEBUG", client)
        wl_claims = [item for item in wl_claims if not _alt_roll_board.blocks_claim(item[0].id, own_key)]
        char_claims = [item for item in char_claims if not _alt_roll_board.blocks_claim(item[0].id, own_key)]

        msg_claimed_id = -1
        if key_mode_only_kakera_param or is_key_mode_kakera_only():
            BotLogger.log("Key mode active, no claim/RT. Skipping character claims.", preset_name, "INFO")
        elif is_character_snipe_allowed(is_external_snipe=False):
            # Wishes first, then value, best first. The rest of the list stays
            # as a fallback in case the chosen claim does not land.
            by_value = lambda x: (x[2], x[0].id)
            if client.claim_right_available:
                msg_claimed_id = await claim_best_collected(
                    sorted(wl_claims, key=by_value, reverse=True)
                    + sorted(char_claims, key=by_value, reverse=True))
            elif client.key_mode and not client.rt_available:
                valid_chars = [x for x in char_claims if x[2] >= client.min_kakera]
                msg_claimed_id = await claim_best_collected(
                    sorted(wl_claims, key=by_value, reverse=True)
                    + sorted(valid_chars, key=by_value, reverse=True))

        if rt_command_in_flight('manual') and not client.claim_right_available:
            deferred_candidates = sorted(wl_claims + char_claims, key=lambda item: (item[2], item[0].id), reverse=True)
            if deferred_candidates:
                msg_pending, _, value_pending, _ = deferred_candidates[0]
                defer_claim_until_manual_rt_ack(msg_pending, False, value_pending)
            return bool(msg_claimed_id != -1)

        if bot_may_use_rt() and not is_key_mode_kakera_only() and not rt_command_in_flight():
            rt_targets = []
            failed_rt_messages = getattr(client, "_rt_failed_message_ids", set())
            for msg, n, v, s in (wl_claims + char_claims):
                if (msg.id == msg_claimed_id
                        or msg.id in client.processed_claim_messages
                        or msg.id in failed_rt_messages):
                    continue
                claims_r, likes_r = parse_mudae_ranks(msg.embeds[0].description or "")
                is_ranked = (client.max_claim_rank > 0 and 0 < claims_r <= client.max_claim_rank) or (client.max_like_rank > 0 and 0 < likes_r <= client.max_like_rank)
                is_series_wl_rt = await series_wishlist_matches(msg, s)
                is_wl_rt = n in client.wishlist or is_series_wl_rt or is_wished_by_self(msg, client.user.id) or is_ranked

                if (is_wl_rt and client.rt_ignore_min_kakera_for_wishlist) or v >= restore_min_kakera():
                    rt_targets.append((msg, n, v))

            rt_targets = _claim_coordinator.filter_available(rt_targets)

            rt_targets.sort(key=lambda x: (x[2], x[0].id), reverse=True)
            for msg_rt, n_rt, v_rt in rt_targets:
                if n_rt in attempted: continue

                # Check and register in global RT tracker
                rt_locked_successfully = _claim_coordinator.reserve_restore(msg_rt.id)

                if not rt_locked_successfully:
                    continue

                try:
                    with _active_clients_lock:
                        account_index = _active_clients.index(client)
                except ValueError:
                    account_index = 0

                rt_delay = random.uniform(0.1, 0.5) * account_index
                if rt_delay > 0:
                    BotLogger.log(f"Staggering $rt send by {rt_delay:.2f}s for account index {account_index}", preset_name, "INFO")
                    if not await active_delay(rt_delay):
                        break

                # Fast validation check before sending $rt
                try:
                    msg_rt = await channel.fetch_message(msg_rt.id)
                except Exception:
                    pass

                already_claimed = False
                if msg_rt.embeds:
                    if get_character_owner(msg_rt.embeds[0]) is not None:
                        already_claimed = True
                if msg_rt.components:
                    claim_buttons = []
                    for comp in msg_rt.components:
                        for btn in comp.children:
                            if hasattr(btn.emoji, 'name') and btn.emoji.name and btn.emoji.name in client.claim_emojis:
                                claim_buttons.append(btn)
                    if not claim_buttons or all(getattr(btn, 'disabled', False) for btn in claim_buttons):
                        already_claimed = True

                if already_claimed:
                    BotLogger.log(f"Aborting RT attempt: {n_rt} has already been claimed/interacted with.", preset_name, "WARN")
                    invalidate_rt_after_failed_attempt(msg_rt.id, reason="rt-target-stale")
                    _claim_coordinator.release_restore(msg_rt.id)
                    continue

                BotLogger.log(f"Attempting RT on {n_rt} ({v_rt})", preset_name, "CLAIM")
                try:
                    if not await send_rt_command(channel):
                        invalidate_rt_after_failed_attempt(msg_rt.id)
                        break
                    attempted.add(n_rt)
                    await claim_character(client, channel, msg_rt, is_rt_claim=True, kakera_value=v_rt)
                    break
                except Exception:
                    pass
                finally:
                    _claim_coordinator.release_all(msg_rt.id)
        if own_rolls and alt_handoff_on():
            # Good rolls of this batch that this account did not claim go to the other accounts.
            try:
                await offer_leftover_rolls_to_alts(mudae_messages)
            except Exception as e:
                BotLogger.log(f"Alt hand-off error: {e}", preset_name, "ERROR", client)
        return bool(msg_claimed_id != -1)

    def regular_kakera_filter_reason(client, msg, embed, *, button=None, is_mk_roll=False, is_external_roll=False):
        """Explain why ordinary Kakera is blocked without blocking spheres or purple."""
        chaos_count = count_chaos_keys(embed)
        marker_text = kakera_embed_text(embed)
        return get_regular_kakera_filter_reason(
            match_mode=client.kakera_filter_match_mode,
            shop_seven_only=client.shop_perk_7_only,
            is_shop_seven=(
                str(getattr(getattr(button, "emoji", None), "name", "")) in ("kakeraC", "kakeraC2")
                and getattr(getattr(button, "style", None), "value", getattr(button, "style", None)) == 1
            ),
            wish_only=client.wish_starwish_kakera_only,
            is_wish=is_wish_or_starwish(msg, embed),
            op5_only=client.op_perk_5_only,
            has_op5=has_op_perk_five_marker(marker_text),
            mk_only=client.mk_only,
            is_mk_roll=is_mk_roll,
            chaos_only=client.only_chaos,
            perk_eight_only=client.perk_eight_only,
            is_external_roll=is_external_roll,
            has_chaos_discount=chaos_count > 0,
            has_perk_eight_discount=has_perk_eight_discount(marker_text),
        )

    def get_active_kakera_emojis(*, is_mk_roll=False, is_external_roll=False, has_chaos_discount=False, has_perk_eight_discount=False, has_op5=False):
        """Single decision path for which Kakera colour list a roll uses.

        Immediate clicks, deferred post-roll clicks and external Kakera
        sniping all resolve their target list through this helper so one
        preset selection cannot drift between code paths.
        """
        return get_kakera_emoji_targets(
            client.kakera_emojis,
            client.chaos_emojis,
            client.sphere_perk_emojis,
            client.mk_kakera_emojis,
            has_chaos_discount=has_chaos_discount,
            has_perk_eight_discount=has_perk_eight_discount,
            is_mk_roll=is_mk_roll,
            is_external_roll=is_external_roll,
            op5_emojis=getattr(client, "op5_kakera_emojis", None),
            has_op5=has_op5,
        )

    def get_all_collectible_kakera_emojis():
        """Union of every context list; only used to pre-check for any button."""
        return (
            list(client.kakera_emojis)
            + list(client.chaos_emojis)
            + list(client.sphere_emojis)
            + list(client.sphere_perk_emojis)
            + list(client.mk_kakera_emojis)
            + list(getattr(client, "op5_kakera_emojis", None) or ())
        )

    def queue_collected_kakera_roll(message):
        """Queue one Discord message once while retaining its component grid."""
        message_id = getattr(message, "id", None)
        if message_id is None:
            return False
        if any(getattr(item, "id", None) == message_id for item in client.collected_kakera_rolls):
            return False
        client.collected_kakera_rolls.append(message)
        return True

    def remember_kakera_snipe_event(message_id):
        """Bound the coarse event guard; button ownership lives in the ledger."""
        client.kakera_reaction_sniped_messages.add(message_id)
        if len(client.kakera_reaction_sniped_messages) > 2000:
            client.kakera_reaction_sniped_messages.clear()
            client.kakera_reaction_sniped_messages.add(message_id)

    def purple_selected_for_any_context():
        """Whether ordinary purple is selectable in at least one roll context."""
        return any(
            list_includes_purple(emojis)
            for emojis in (
                client.kakera_emojis,
                client.chaos_emojis,
                client.sphere_perk_emojis,
                client.mk_kakera_emojis,
                getattr(client, "op5_kakera_emojis", None),
            )
        )

    def has_collectible_kakera_button(components, allowed_emojis):
        """Return whether this preset may click at least one Kakera button."""
        allowed = set(allowed_emojis or ())
        for component in components or ():
            for button in getattr(component, "children", ()) or ():
                if kakera_button_is_eligible(button, allowed, None):
                    return True
        return False

    def is_green_kakera(button):
        name = str(getattr(getattr(button, "emoji", None), "name", "") or "").rstrip("2")
        return name in (*KAKERA_EMOJIS, "kakeraG", "kakeraT") and check_is_green(button)

    def kakera_button_is_eligible(button, target_list, filter_reason, allow_special_purple=False):
        if getattr(button, "disabled", False):
            return False
        if is_green_kakera(button):
            return True
        name = str(getattr(getattr(button, "emoji", None), "name", "") or "")
        clean = name.rstrip("2")
        if is_character_sphere_emoji(name):
            if sphere_target_matches(name, client.sphere_click_targets):
                return True
            # Quota-free spheres would not use up the last buttons, so they
            # keep following the colour list.
            return (
                normalize_character_sphere_emoji(name).casefold() not in SPHERE_QUOTA_FREE_EMOJIS
                and client.sphere_button_budget.nearly_used(client.sphere_collect_any_last)
            )
        if clean == "kakeraP":
            # Ordinary purple follows the roll context's selected colours.
            # Only the post-claim special collection may exceed that list,
            # and only when collect_purple_kakera explicitly allows it.
            if list_includes_purple(target_list):
                return True
            return bool(allow_special_purple and client.collect_purple_kakera)
        allowed = {str(item) for item in target_list or ()}
        return filter_reason is None and (name in allowed or clean in allowed)

    def kakera_click_details(msg, button, *, is_mk_roll=False, is_snipe=False, allow_special_purple=False):
        embed = msg.embeds[0] if getattr(msg, "embeds", None) else None
        chaos_count = count_chaos_keys(embed)
        marker_text = kakera_embed_text(embed)
        has_sp_perk = has_perk_eight_discount(marker_text)
        filter_reason = regular_kakera_filter_reason(
            client, msg, embed, button=button,
            is_mk_roll=is_mk_roll, is_external_roll=is_snipe,
        )
        target_list = get_active_kakera_emojis(
            is_mk_roll=is_mk_roll, is_external_roll=is_snipe,
            has_chaos_discount=chaos_count > 0,
            has_perk_eight_discount=has_sp_perk,
            has_op5=has_op_perk_five_marker(marker_text),
        )
        if not kakera_button_is_eligible(button, target_list, filter_reason, allow_special_purple):
            return None
        name = str(getattr(getattr(button, "emoji", None), "name", "") or "")
        is_free = name.rstrip("2") == "kakeraP" or is_character_sphere_emoji(name) or is_green_kakera(button)
        cost = calculate_kakera_power_cost(
            client.dk_consumption, has_chaos_discount=chaos_count > 0,
            has_perk_eight_discount=has_sp_perk, is_external_roll=is_snipe, is_free=is_free,
        )
        return cost, chaos_count, has_sp_perk

    async def prepare_kakera_click(msg, button, *, is_mk_roll=False, is_snipe=False, allow_special_purple=False, allow_refill=True):
        details = kakera_click_details(
            msg, button, is_mk_roll=is_mk_roll, is_snipe=is_snipe,
            allow_special_purple=allow_special_purple,
        )
        if details is None:
            return None
        cost, chaos_count, has_sp_perk = details
        name = button.emoji.name
        needs_reaction = cost > 0 or (name.rstrip('2') == 'kakeraP' and not is_green_kakera(button) and not client.collect_purple_kakera)
        if needs_reaction and not is_kakera_reaction_allowed() and not ((chaos_count > 0 and not is_snipe) or has_sp_perk):
            # The block usually means "out of power": a $dk lifts it at once.
            if not (cost > 0 and allow_refill and await refill_dk_if_needed(msg.channel, cost)
                    and is_kakera_reaction_allowed()):
                return None
        current_pow = get_current_dk_power()

        if cost > 0 and current_pow is None:
            request_status_refresh({"power"}, reason="power-unknown", urgent=True)
            return None
        if cost > 0 and allow_refill:
            await refill_dk_if_needed(msg.channel, cost)
            current_pow = get_current_dk_power()

        if cost > 0 and current_pow < cost:
            log_name = button.emoji.name if hasattr(button.emoji, 'name') else 'Kakera'
            if not hasattr(client, 'last_power_warn') or (time.time() - getattr(client, 'last_power_warn', 0) > 60):
                BotLogger.log(f"Insufficient Power ({current_pow}% < {cost}%). Skipping {log_name}.", preset_name, "WARN")
                client.last_power_warn = time.time()
            return None

        if cost > 0 and client.kakera_power_thresholds:
            base_name = name.rstrip('2')
            # The 10+ key and Perk 8 discount only applies to self-rolls (when is_snipe is False)
            is_chaos = bool((chaos_count > 0 or has_sp_perk) and not is_snipe)
            spec_name = f"chaos_{base_name}" if is_chaos else base_name
            threshold = resolve_kakera_power_threshold(
                client.kakera_power_thresholds,
                name,
                chaos_count=chaos_count,
                has_perk_eight_discount=has_sp_perk,
                is_snipe=is_snipe,
            )
            if threshold is None and not is_chaos:
                threshold = first_configured(client.kakera_power_thresholds, spec_name, base_name, name)
            if threshold is not None and current_pow < threshold:
                BotLogger.log(f"Power ({current_pow}%) below threshold ({threshold}%) for {spec_name}. Waiting.", preset_name, "INFO")
                return None

        return cost

    async def send_claim_click(button, pending, timeout=2.0):
        """Start a claim immediately without treating a missing Discord ACK as a failed send.

        Returns (click_sent, response_observed), where response_observed is True
        if either Discord acknowledged the interaction or Mudae supplied an
        authoritative claim response (text confirmation or cooldown rejection).
        """
        task = client.loop.create_task(guarded_click(button))

        def consume_late_result(done_task):
            try:
                done_task.exception()
            except (asyncio.CancelledError, Exception):
                pass

        task.add_done_callback(consume_late_result)

        def has_conclusive_evidence():
            if client.pending_claim is not pending:
                return bool(pending.get("finalized"))
            if pending.get("rejected_by_cooldown"):
                return True
            text_ev = getattr(client, "_claim_text_evidence", None)
            return text_ev is not None and getattr(text_ev, "outcome", None) in (ClaimOutcome.SUCCESS, ClaimOutcome.FAILURE)

        event = getattr(client, "_claim_evidence_event", None)
        deadline = time.monotonic() + timeout
        while True:
            if has_conclusive_evidence():
                return True, True

            if task.done():
                return bool(task.result()), True

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break

            event_waiter = None
            if event is not None:
                event.clear()
                event_waiter = client.loop.create_task(event.wait())
                wait_targets = (task, event_waiter)
            else:
                wait_targets = (task,)

            try:
                await asyncio.wait(
                    wait_targets,
                    timeout=remaining,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                if event_waiter is not None and not event_waiter.done():
                    event_waiter.cancel()
                    try:
                        await event_waiter
                    except (asyncio.CancelledError, Exception):
                        pass

        pending["ack_delayed"] = True
        return True, False

    async def collect_refreshed_purple_after_claim(channel, msg, is_snipe=False):
        """Collect a purple button that appears only after Mudae updates a claimed roll."""
        if not client.collect_purple_kakera or client.is_paused:
            return False
        refreshed = None
        for attempt in range(8):
            try:
                refreshed = await channel.fetch_message(msg.id)
            except Exception:
                refreshed = None
            if refreshed is not None and has_purple_kakera_button(refreshed.components):
                BotLogger.log(
                    "Post-claim Purple Kakera detected on the refreshed roll.",
                    preset_name,
                    "KAKERA",
                )
                return await claim_character(
                    client,
                    channel,
                    refreshed,
                    is_kakera=True,
                    is_snipe=is_snipe,
                    allow_special_purple=True,
                )
            if attempt < 7 and not await active_delay(0.5):
                return False
        BotLogger.log(
            "Post-claim Purple Kakera not present after refreshing the roll.",
            preset_name,
            "DEBUG",
            client,
        )
        return False

    # ------------------------------------------------------------------
    # Claim the best roll when nothing meets the minimum (mudae_core.best_roll_claim).
    # One round per batch of this account's own rolls.
    # ------------------------------------------------------------------
    best_roll_board = _best_roll.BestRollBoard()

    def best_roll_message(message_id):
        for cached in reversed(list(getattr(client, "cached_messages", None) or ())):
            if getattr(cached, "id", None) == message_id:
                return cached
        return None

    def note_best_roll(message, card, k_val, qualifies, avoided):
        """An own roll of a running batch: a qualifying roll stands the round down, any other is a candidate."""
        if qualifies:
            start = best_roll_board.mark_qualified(preset_name, f"{card} met the claim rules")
        else:
            embed = message.embeds[0] if getattr(message, "embeds", None) else None
            if (avoided or embed is None or is_free_event(embed) or get_character_owner(embed) is not None
                    or not has_claim_option(message, embed, client.claim_emojis)):
                return
            # The claim window counts from when the roll appeared, not from when it reached us
            # (the same roll_age_seconds the panic-window skip uses).
            age = min(roll_age_seconds(getattr(message, "created_at", None)) or 0.0, 10.0)
            candidate = _best_roll.Candidate(message.id, card, k_val, getattr(message.channel, "id", None),
                                             time.monotonic() - age)
            start = best_roll_board.add(preset_name, candidate, floor=client.claim_best_min_kakera)
        if start:
            client.loop.create_task(drive_best_roll_round())

    def note_character_claimed():
        """A character claim of this account went out: the open round stands down."""
        best_roll_board.note_claimed(preset_name)

    def best_roll_policy_allows():
        """Every round, or the last round: no further batch finishes before the claim reset."""
        if _best_roll.normalize_when(client.claim_best_when) == _best_roll.WHEN_EVERY_ROUND:
            return True
        batches = []
        if client.rolling_enabled and not client.is_paused:
            try:
                speed = max(1.0, float(client.roll_speed or 1))
            except (TypeError, ValueError):
                speed = 1.0
            size = getattr(client, "_best_roll_batch_size", 0) or 10
            batches.append((getattr(client, "roll_reset_at_utc", None), datetime.timedelta(seconds=size * speed)))
        return _best_roll.is_last_round(now=datetime.datetime.now(timezone.utc),
                                        claim_reset_at=client.next_claim_reset_at_utc, next_batches=batches)

    def best_roll_excluded(candidate):
        """Why the round's roll may not be claimed now, or None."""
        if _claim_coordinator.is_reserved(candidate.message_id):
            return "someone is already claiming it"
        if _alt_roll_board.blocks_claim(candidate.message_id, _account_link_key(client)):
            # Main/alt claims: the roll is offered to another account of this profile.
            return "it is offered to another account of this profile"
        message = best_roll_message(candidate.message_id)
        if message is not None and getattr(message, "embeds", None):
            embed = message.embeds[0]
            if get_character_owner(embed) is not None:
                return "it is already claimed"
            if not has_claim_option(message, embed, client.claim_emojis):
                return "it has no claim button any more"
        return None

    def best_roll_restore_possible():
        """Could $rt take a best roll now (value aside)? Only for the round's timing.

        Uses the same $rt rule as every other claim (restore_rule_now), so
        "Use $rt for a valuable roll" counts here too."""
        automatic, minimum = restore_rule_now()
        return bool(not client.claim_right_available and automatic and minimum > 0 and client.rt_available)

    async def drive_best_roll_round():
        """One driver per round: expiry while rolling, then the end of the batch."""
        number = best_roll_board.round_number(preset_name)
        try:
            while not client.is_closed():
                if best_roll_board.round_number(preset_name) != number or not best_roll_board.is_open(preset_name):
                    return
                rolling = bool(client.is_actively_rolling or getattr(client, "is_timing_mode_active", False))
                lead = _best_roll.expiry_lead(claim_available=client.claim_right_available,
                                              restore_possible=best_roll_restore_possible())
                decision = best_roll_board.step(
                    preset_name, time.monotonic(), rolling=rolling,
                    policy_allows=best_roll_policy_allows(), exclude=best_roll_excluded, lead=lead,
                )
                kind, candidate = decision.kind, decision.candidate
                if kind == "wait":
                    await asyncio.sleep(_best_roll.DRIVER_STEP_SECONDS)
                    continue
                if kind == "let_go":
                    BotLogger.log(_best_roll.let_go_line(candidate.card, candidate.kakera), preset_name, "INFO", client)
                    continue
                if kind == "below_floor":
                    BotLogger.log(_best_roll.below_floor_line(candidate.card, candidate.kakera, client.claim_best_min_kakera),
                                  preset_name, "INFO", client)
                elif kind == "not_now":
                    BotLogger.log(_best_roll.not_now_line(candidate.card, candidate.kakera), preset_name, "DEBUG", client)
                elif kind == "claim":
                    try:
                        await asyncio.wait_for(claim_best_roll(
                            candidate.message_id, candidate.channel_id, candidate.card, candidate.kakera,
                            candidate.deadline,
                        ), timeout=40.0)
                    finally:
                        best_roll_board.finish(preset_name)
                return
        except asyncio.CancelledError:
            best_roll_board.close(preset_name)
            raise
        except Exception as e:
            best_roll_board.close(preset_name)
            BotLogger.log(f"Best roll claim error: {e}", preset_name, "ERROR", client)

    async def claim_best_roll(message_id, channel_id, card, kakera, deadline):
        """Claim the round's best roll: with the claim if there is one, else with $rt by the $rt settings."""
        def give_up(why):
            BotLogger.log(_best_roll.not_claiming_line(card, kakera, why), preset_name, "INFO", client)
            return False

        message = best_roll_message(message_id)
        if message is None or not getattr(message, "embeds", None):
            return give_up("the roll is no longer cached")
        if getattr(getattr(message, "channel", None), "id", None) != channel_id:
            return give_up("it is not in this account's roll channel")
        embed = message.embeds[0]
        if (not is_character_embed(embed) or is_free_event(embed) or get_character_owner(embed) is not None
                or not has_claim_option(message, embed, client.claim_emojis)):
            return give_up("it is no longer claimable")
        if str(card or "").strip().lower() in client.avoid_list:
            return give_up("it is on the avoid list")
        if is_key_mode_kakera_only():
            return give_up("key mode without a claim or $rt")
        refresh_predicted_claim_and_rt()
        if client.is_paused or key_limit_blocks(client, AREA_OTHER) or is_maintenance_active() or is_inactive_hour():
            return give_up("the bot is paused or resting")
        if getattr(client, "is_claiming", False) or getattr(client, "pending_claim", None) is not None:
            return give_up("another claim is being sent")
        if _claim_coordinator.is_reserved(message_id) or message_id in client.processed_claim_messages:
            return give_up("someone is already claiming it")
        restore = not client.claim_right_available
        if restore:
            # One $rt decision for every claim: restore_rule_now() ("Use $rt for a valuable roll" or the older pair).
            rt_automatic, rt_minimum = restore_rule_now()
            why = _best_roll.restore_blocker(
                rt_min_kakera=rt_minimum, kakera=kakera, auto_rt_enabled=rt_automatic,
                rt_available=client.rt_available, rt_only_self_rolls=client.rt_only_self_rolls,
                own_roll=True, rt_in_flight=rt_command_in_flight(),
                valuable_rt=getattr(client, "rt_valuable_roll_enabled", False),
            )
            if why == _best_roll.RT_MIN_UNSET:
                return give_up("the claim is used")
            if why is None and not _best_roll.restore_in_time(time.monotonic(), deadline):
                why = _best_roll.RT_TOO_LATE
            if why is not None:
                BotLogger.log(_best_roll.restore_not_used_line(card, kakera, why), preset_name, "INFO", client)
                return False
            BotLogger.log(_best_roll.restore_claiming_line(card, kakera), preset_name, "CLAIM", client)
        else:
            if time.monotonic() >= deadline:
                return give_up("its claim window closed")
            BotLogger.log(_best_roll.claiming_line(card, kakera), preset_name, "CLAIM", client)
        # The usual claim path; with no claim it sends $rt, waits for Mudae's check mark, then clicks.
        return bool(await claim_character(client, message.channel, message, kakera_value=kakera, allow_rt=restore))

    async def claim_character(client, channel, msg, is_kakera=False, is_rt_claim=False, is_snipe=False, is_free_claim=False, kakera_value=None, is_mk_roll=False, is_purple_only=False, allow_special_purple=False, allow_rt=True):
        if client.is_paused or not msg or not msg.embeds: return False

        def skip_line(reason, level="CLAIM"):
            try:
                card = (msg.embeds[0].author.name or "a roll").strip()
            except Exception:
                card = "a roll"
            BotLogger.log(f"Not claiming {card}: {reason}.", preset_name, level, client)

        if not is_kakera and getattr(client, 'is_claiming', False):
            skip_line("another claim of this account is still being sent")
            return False

        rt_registered = False
        claim_registered = False
        if not is_kakera and msg.id in client.processed_claim_messages:
            skip_line("this account already handled this roll", "DEBUG")
            return False
        if not is_kakera and _alt_roll_board.blocks_claim(msg.id, _account_link_key(client)):
            # Offered to another account of this profile: only that offer may claim it.
            skip_line("it is offered to another account of this profile", "DEBUG")
            return False

        embed = msg.embeds[0]
        char_name = (embed.author.name if embed.author else "Unknown").strip()
        BotLogger.log(f"claim_character: '{char_name}' | k={is_kakera} rt={is_rt_claim} s={is_snipe} f={is_free_claim}", preset_name, "DEBUG", client)

        kakera_str = ""
        val = kakera_value
        if not is_kakera and not is_free_claim:
            if val is None:
                m = re.search(REGEX_PATTERNS["KAKERA_VALUE"], embed.description or "")
                val = re.sub(r"[^\d]", "", m.group(1)) if m else None
            if val is not None: kakera_str = f" ({val} ka)"

        if not is_kakera and not is_rt_claim and not is_free_claim and not is_character_snipe_allowed(is_external_snipe=is_snipe):
            skip_line("no claim and no usable $rt now")
            return False

        if not is_kakera and not is_free_claim and not is_rt_claim and not client.claim_right_available:
            if defer_claim_until_manual_rt_ack(msg, is_snipe, kakera_value):
                BotLogger.log("Claim deferred while this account's manual $rt awaits acknowledgement.", preset_name, "INFO")
                return False

        if not is_kakera:
            if (allow_rt and not is_free_claim and not is_rt_claim
                    and not client.claim_right_available and client.rt_available):
                # Snipes reach here without the value gate the self-roll paths apply,
                # so "Restore for Wishlist" off must still keep $rt for min_kakera cards.
                try:
                    rt_value = int(re.sub(r"[^\d]", "", str(val))) if val is not None else 0
                except ValueError:
                    rt_value = 0
                claims_rt, likes_rt = parse_mudae_ranks(embed.description or "")
                is_ranked_rt = (client.max_claim_rank > 0 and 0 < claims_rt <= client.max_claim_rank) or (client.max_like_rank > 0 and 0 < likes_rt <= client.max_like_rank)
                series_line = (embed.description or "").splitlines()[0].lower() if embed.description else ""
                is_wishlist_rt = (
                    char_name.lower() in client.wishlist
                    or is_wished_by_self(msg, client.user.id)
                    or is_ranked_rt
                    or await series_wishlist_matches(msg, series_line, known_self_roll=None if is_snipe else True)
                )
                if not can_spend_restore_on_character(
                    rt_value,
                    restore_min_kakera(),
                    is_wishlist_rt,
                    client.rt_ignore_min_kakera_for_wishlist,
                ):
                    allow_rt = False
                    log_rt_not_used(msg.id, char_name, rt_value, restore_skip_reason(
                        auto_rt_enabled=restore_rule_now()[0], rt_available=True, kakera_value=rt_value,
                        restore_minimum=restore_min_kakera(), is_wishlist_target=is_wishlist_rt,
                        restore_for_wishlist=client.rt_ignore_min_kakera_for_wishlist,
                        valuable_rt=getattr(client, "rt_valuable_roll_enabled", False)))
            # Check lock and register
            needs_rt = (
                allow_rt
                and not is_free_claim
                and not is_rt_claim
                and not client.claim_right_available
                and bot_may_use_rt()
                and not (is_snipe and client.rt_only_self_rolls)
            )
            if needs_rt and rt_command_in_flight():
                if defer_claim_until_manual_rt_ack(msg, is_snipe, kakera_value):
                    BotLogger.log("Claim deferred while this account's manual $rt awaits acknowledgement.", preset_name, "INFO")
                return False
            if not is_free_claim and not is_rt_claim and not client.claim_right_available and not needs_rt:
                if not allow_rt:
                    BotLogger.log(f"Claim skipped for {char_name}: this claim policy does not allow $rt.", preset_name, "DEBUG", client)
                return False
            if needs_rt:
                rt_locked_successfully = _claim_coordinator.reserve_restore(msg.id)
                rt_registered = rt_locked_successfully
                if not rt_locked_successfully:
                    return False
            else:
                claim_locked_successfully = _claim_coordinator.reserve_claim(msg.id, allow_reserved_restore=is_rt_claim)
                claim_registered = claim_locked_successfully

                if not claim_locked_successfully:
                    return False

            client.is_claiming = True
            client.processed_claim_messages.add(msg.id)
            if len(client.processed_claim_messages) > 1000:
                client.processed_claim_messages.clear()
        try:
            if not is_kakera and not is_free_claim and not is_rt_claim:
                if needs_rt:
                    if rt_command_in_flight():
                        defer_claim_until_manual_rt_ack(msg, is_snipe, kakera_value)
                        return False
                    try:
                        with _active_clients_lock:
                            account_index = _active_clients.index(client)
                    except ValueError:
                        account_index = 0

                    rt_delay = random.uniform(0.1, 0.5) * account_index
                    if rt_delay > 0:
                        BotLogger.log(f"Staggering $rt send by {rt_delay:.2f}s for account index {account_index}", preset_name, "INFO")
                        if not await active_delay(rt_delay): return False

                    # Fast validation check before sending $rt
                    try:
                        msg = await channel.fetch_message(msg.id)
                    except Exception:
                        pass

                    already_claimed = False
                    if msg.embeds:
                        if get_character_owner(msg.embeds[0]) is not None:
                            already_claimed = True
                    if msg.components:
                        claim_buttons = []
                        for comp in msg.components:
                            for btn in comp.children:
                                if hasattr(btn.emoji, 'name') and btn.emoji.name and btn.emoji.name in client.claim_emojis:
                                    claim_buttons.append(btn)
                        if not claim_buttons or all(getattr(btn, 'disabled', False) for btn in claim_buttons):
                            already_claimed = True

                    if already_claimed:
                        BotLogger.log(f"Aborting $rt command: {char_name} has already been claimed/interacted with.", preset_name, "WARN")
                        invalidate_rt_after_failed_attempt(msg.id, reason="rt-target-stale")
                        return False

                    if getattr(client, "rt_valuable_roll_enabled", False):
                        BotLogger.log(valuable_rt_line(char_name, kakera_value, restore_min_kakera()), preset_name, "CLAIM", client)
                    BotLogger.log(f"Using RT for {char_name}", preset_name, "CLAIM")
                    try:
                        if not await send_rt_command(channel):
                            invalidate_rt_after_failed_attempt(msg.id)
                            return False
                    except Exception as e:
                        BotLogger.log(f"RT Failed: {e}", preset_name, "ERROR")
                        invalidate_rt_after_failed_attempt(msg.id)
                        return False

                    # Transition to claim lock
                    claim_locked_successfully = _claim_coordinator.transition_restore_to_claim(msg.id)
                    claim_registered = claim_locked_successfully
                    rt_registered = False

                    if not claim_locked_successfully:
                        return False

            if is_free_claim and not await active_delay(random.uniform(1.0, 2.5)): return False

            if is_kakera:
                clicked = False
                if msg.components:
                    all_btns_tracked = []
                    for row_idx, comp in enumerate(msg.components):
                        for child_idx, btn in enumerate(comp.children):
                            if hasattr(btn.emoji, 'name') and btn.emoji.name:
                                name = btn.emoji.name
                                name_clean = name.rstrip('2')
                                if is_purple_only and name_clean != 'kakeraP':
                                    continue
                                if kakera_button_is_eligible(btn, (*KAKERA_EMOJIS, "kakeraG", "kakeraT"), None):
                                    all_btns_tracked.append({
                                        'btn': btn, 'custom_id': btn.custom_id,
                                        'pos': (row_idx, child_idx), 'emoji_name': name
                                    })

                    prio_map = {k.strip(): (idx + 1) * 10 for idx, k in enumerate(reversed(client.kakera_priority_order))}
                    for s in client.sphere_emojis: prio_map[s] = 999
                    prio_map['kakeraP'] = 999

                    all_btns_tracked.sort(key=lambda item: prio_map.get(item['emoji_name'].rstrip('2'), 0), reverse=True)

                    buttons_to_click = all_btns_tracked

                    if not buttons_to_click:
                        available = [
                            getattr(getattr(button, "emoji", None), "name", "?")
                            for component in msg.components
                            for button in component.children
                            if getattr(getattr(button, "emoji", None), "name", None)
                        ]
                        BotLogger.log(
                            f"Kakera skipped for {char_name}: no enabled button matches this roll's emoji list "
                            f"(available: {', '.join(available) or 'none'}).",
                            preset_name,
                            "DEBUG",
                            client,
                        )

                    clicked_count = 0
                    for item in buttons_to_click:
                        btn = item['btn']
                        custom_id = item['custom_id']
                        pos = item['pos']
                        name = item['emoji_name']

                        if clicked_count > 0:
                            try:
                                msg = await channel.fetch_message(msg.id)
                                btn = find_refreshed_component_button(
                                    msg.components,
                                    custom_id=custom_id,
                                    position=pos,
                                    emoji_name=name,
                                )
                                if btn is None:
                                    continue
                            except Exception: break

                        if getattr(btn, 'disabled', False):
                            continue

                        async with get_kakera_action_lock():
                            if client.debug_mode:
                                ws_ref = getattr(client, 'ws', None)
                                sid = getattr(ws_ref, 'session_id', None) if ws_ref else None
                                BotLogger.log(f"Kakera Click: custom_id={getattr(btn, 'custom_id', 'N/A')} | name={name} | session_id={sid}", preset_name, "DEBUG", client)

                            try:
                                click_ok = await click_kakera_with_confirmation(
                                    channel,
                                    msg,
                                    btn,
                                    custom_id=custom_id,
                                    position=pos,
                                    emoji_name=name,
                                    character_name=char_name,
                                    is_mk_roll=is_mk_roll,
                                    is_snipe=is_snipe,
                                    allow_special_purple=allow_special_purple,
                                )
                                if not click_ok:
                                    continue
                                if not is_character_sphere_emoji(name):
                                    estimated_power = get_current_dk_power()
                                    power_text = f"{estimated_power}%" if estimated_power is not None else "unknown"
                                    BotLogger.log(f"Kakera click sent: {char_name} [{name}] (Estimated Pw: {power_text})", preset_name, "KAKERA")
                                clicked = True
                                clicked_count += 1
                                client._last_kakera_click_ts = time.time()
                                if not await active_delay(0.6):
                                    return clicked
                            except discord.HTTPException as e:
                                BotLogger.log(f"Kakera click failed (HTTP {getattr(e, 'status', '?')}): {getattr(e, 'text', str(e))[:100]}", preset_name, "ERROR")
                            except Exception as e:
                                BotLogger.log(f"Kakera click error: {e}", preset_name, "ERROR")
                if (
                    clicked
                    and is_snipe
                    and client.enable_kakera_snipe_chat_reactions
                    and client.kakera_snipe_chat_messages
                ):
                    schedule_snipe_chat_message(
                        channel, client.kakera_snipe_chat_messages, "Kakera snipe chat reaction",
                    )
                return clicked

            clicked_claim = False
            if msg.components:
                for comp in msg.components:
                    if clicked_claim: break
                    for btn in comp.children:
                        has_emoji = hasattr(btn.emoji, 'name') and btn.emoji.name is not None
                        is_claim_button = has_emoji and btn.emoji.name in client.claim_emojis
                        if getattr(btn, "disabled", False):
                            continue
                        # An event card's button carries the event's own emoji,
                        # such as a candy, which is rarely in Claim Emojis.
                        is_verified_free_button = (has_emoji and is_free_event(embed)) or (is_claim_button and check_is_green(btn))
                        if (is_free_claim and is_verified_free_button) or (not is_free_claim and is_claim_button):
                            if client.debug_mode:
                                ws_ref = getattr(client, 'ws', None)
                                sid = getattr(ws_ref, 'session_id', None) if ws_ref else None
                                BotLogger.log(f"Claim Click: custom_id={getattr(btn, 'custom_id', 'N/A')} | session_id={sid}", preset_name, "DEBUG", client)

                            _claim_kv = kakera_value or parsed_kakera_value(val)
                            _claim_series = embed.description.splitlines()[0] if embed and embed.description else ""
                            pending = prepare_pending_claim(
                                msg, char_name, is_snipe, _claim_kv, _claim_series,
                                consumes_claim=not is_free_claim, is_rt_claim=is_rt_claim,
                            )
                            claim_success = False
                            BotLogger.log(f"Claim attempt: {char_name}{kakera_str}", preset_name, "CLAIM" if not is_free_claim else "INFO")
                            for attempt in range(3):
                                try:
                                    click_sent, response_observed = await send_claim_click(btn, pending)
                                    if not click_sent:
                                        break
                                    claim_success = True
                                    if is_free_claim:
                                        client._free_event_bonus_until = time.monotonic() + FREE_EVENT_BONUS_WINDOW_SECONDS
                                    if not response_observed:
                                        BotLogger.log(
                                            f"Claim click sent for {char_name}; Discord ACK is delayed, verifying without a duplicate click.",
                                            preset_name,
                                            "WARN",
                                        )
                                    break
                                except Exception as e:
                                    if attempt < 2:
                                        BotLogger.log(f"Claim click failed (attempt {attempt+1}/3): {e}. Retrying...", preset_name, "WARN")
                                        if not await active_delay(0.5):
                                            break
                                    else:
                                        BotLogger.log(f"Claim click failed after 3 attempts: {e}", preset_name, "ERROR")

                            if claim_success:
                                BotLogger.log(f"Verifying claim outcome: {char_name}{kakera_str}", preset_name, "CLAIM" if not is_free_claim else "INFO")
                                clicked_claim = True
                                claim_outcome = await verify_snipe_outcome(client, channel, msg, pending)
                                remember_claim_outcome(msg.id, claim_outcome)
                                if claim_outcome == ClaimOutcome.SUCCESS:
                                    await collect_refreshed_purple_after_claim(channel, msg, is_snipe=is_snipe)
                                note_character_claimed()
                                return True
                            release_failed_claim(getattr(msg, "id", None), pending)

            if not clicked_claim and has_claim_option(msg, embed, client.claim_emojis):
                try:
                    if client.is_paused:
                        return False
                    reaction_emoji = random.choice(client.randomized_claim_reactions)
                    _react_kv = kakera_value or parsed_kakera_value(val)
                    _react_series = embed.description.splitlines()[0] if embed and embed.description else ""
                    pending = prepare_pending_claim(
                        msg, char_name, is_snipe, _react_kv, _react_series,
                        consumes_claim=not is_free_claim, is_rt_claim=is_rt_claim,
                    )
                    if not await guarded_reaction(msg, reaction_emoji):
                        release_failed_claim(getattr(msg, "id", None), pending)
                        return False
                    BotLogger.log(f"Claiming {char_name}{kakera_str} (Reaction: {reaction_emoji})", preset_name, "CLAIM")
                    claim_outcome = await verify_snipe_outcome(client, channel, msg, pending)
                    remember_claim_outcome(msg.id, claim_outcome)
                    if claim_outcome == ClaimOutcome.SUCCESS:
                        await collect_refreshed_purple_after_claim(channel, msg, is_snipe=is_snipe)
                    note_character_claimed()
                    return True
                except Exception as e:
                    release_failed_claim(getattr(msg, "id", None), locals().get('pending'))
                    BotLogger.log(f"Reaction fallback FAILED: {e}", preset_name, "ERROR")
                    return False
            return False
        finally:
            if not is_kakera:
                client.is_claiming = False
                if claim_registered or rt_registered:
                    _claim_coordinator.release_all(msg.id)

    def remember_claim_outcome(message_id, outcome):
        """The verified outcome of this account's claim click (read by the hand-off judge)."""
        outcomes = client._claim_outcomes
        outcomes[message_id] = outcome
        while len(outcomes) > 100:
            del outcomes[next(iter(outcomes))]

    async def humanized_wait_and_proceed(client, channel, base_reset_minutes, reason="reset", *, hard_deadline=False, boundary_fields=None):
        """Wait for a state boundary before requesting status.

        ``hard_deadline`` is intentionally supplied by the scheduler, never
        inferred from a display reason: reset availability must be discovered
        on time; check_status applies timing variation to the query itself.
        """
        min_wait = max(0.0, base_reset_minutes * 60)
        if min_wait <= 0: min_wait = max(client.delay_seconds + 60, 240)
        wait_seconds = min_wait

        if hard_deadline:
            BotLogger.log(f"Waiting {wait_seconds/60:.1f}m for hard state deadline ({reason}).", preset_name, "RESET")
        else:
            BotLogger.log(f"Waiting {wait_seconds/60:.1f}m ({reason}).", preset_name, "RESET")
        deadline = time.monotonic() + wait_seconds
        # A fresh $tu defers spheres until claim/roll state is settled. Drain
        # before sleeping: check_status's finally may be a full reset away.
        # Keep the original deadline so playing boards does not delay reset.
        await drain_deferred_independent_work(channel)
        while True:
            if getattr(client, "_runtime_stopping", False):
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            await _interruptible_sleep(remaining)
            if getattr(client, "_runtime_stopping", False):
                return
            if client.is_paused:
                return
            if time.monotonic() >= deadline:
                break
            # A stale wake event used to abort the visible wait, while the
            # status loop still observed only the shorter base deadline. That
            # allowed a cached roll reset to be scheduled again before a
            # fresh $tu. Only real work should interrupt this wait.
            if status_dirty_fields(client) or client.scheduled_roll_due:
                return

        if hard_deadline:
            if boundary_fields:
                # Known anchored boundaries are internal scheduler events, not
                # an instruction to emit a visible `/tu`.  Preserve the old
                # dirty/status path only when no trustworthy local prediction
                # actually advanced.
                predicted_fields = advance_predicted_reset_cycles(datetime.datetime.now(timezone.utc))
                unresolved_fields = set(boundary_fields) - set(predicted_fields)
                if predicted_fields and not unresolved_fields:
                    client._local_boundary_wake_pending = True
                    return
                owner = getattr(client, "normal_roll_action_owner", None)
                if owner is not None and (owner.is_pending(getattr(client, "current_roll_cycle_id", None)) or (owner.state == "pending" and owner.cycle_id is not None)):
                    unresolved_fields.discard("rolls")
                if unresolved_fields:
                    mark_status_dirty(client, unresolved_fields, reason=f"{reason}-boundary", urgent=True)
                    event = getattr(client, "_immediate_check_event", None)
                    if event is not None:
                        event.set()
            # Boundary discovery takes precedence over inactive-hour and action
            # pacing. The next status cycle performs the reconciliation; any
            # timing variation belongs to the next physical status query.
            return

        if is_inactive_hour():
            wait_s = seconds_until_active()
            BotLogger.log(f"Inactive hours. Sleeping {wait_s/60:.0f}m.", preset_name, "RESET")
            await _interruptible_sleep(wait_s)
            if getattr(client, "_runtime_stopping", False):
                return
            if client.is_paused:
                return

        if client.humanization_enabled and not hard_deadline:
            while True:
                try:
                    last_msg = None
                    async for m in channel.history(limit=1): last_msg = m
                    if not last_msg: break
                    diff = (datetime.datetime.now(timezone.utc) - last_msg.created_at).total_seconds()
                    if diff >= client.humanization_inactivity_seconds: break
                    await _interruptible_sleep(client.humanization_inactivity_seconds - diff + 0.5)
                    if client.is_paused:
                        return
                except asyncio.CancelledError:
                    raise
                except Exception: break

    async def handle_birthday_candle(msg):
        if not await active_delay(random.uniform(0.5, 2.0)):
            return
        if msg.components:
            for comp in msg.components:
                for btn in comp.children:
                    if hasattr(btn.emoji, 'name') and btn.emoji.name == '🕯️':
                        try:
                            if not await guarded_click(btn):
                                return
                            c_name = msg.embeds[0].author.name if msg.embeds and msg.embeds[0].author else "Unknown"
                            BotLogger.log(f"🕯️ Clicked candle for {c_name}", preset_name, "CLAIM")
                        except Exception: pass
                        return

    def schedule_farm_release_after_other_claim(message, previous_message=None):
        """Release farm targets claimed by a peer, including owner-only embed edits."""
        if (
            client.is_paused
            or is_maintenance_active()
            or is_inactive_hour()
            or getattr(getattr(message, "author", None), "id", None) != TARGET_BOT_ID
            or not client.farm_character_enabled
            or not client.farm_characters
            or not client.farm_forcedivorce_after_other_claim
        ):
            return False

        channel_id = getattr(getattr(message, "channel", None), "id", None)
        watched_channel = (
            channel_id == client.target_channel_id
            or (client.snipe_mode and channel_id in client.snipe_channels)
            or (
                client.kakera_reaction_snipe_mode_active
                and channel_id in client.kakera_snipe_channels
            )
        )
        if not watched_channel:
            return False

        if getattr(message, "embeds", None):
            embed = message.embeds[0]
            char_name = getattr(getattr(embed, "author", None), "name", "")
            if is_farm_character_name(char_name):
                owner = get_character_owner(embed)
                previous_owner = None
                if previous_message is not None and getattr(previous_message, "embeds", None):
                    previous_owner = get_character_owner(previous_message.embeds[0])
                if owner and owner != previous_owner:
                    owner_evidence = classify_claim_owner(
                        owner,
                        claim_identities(getattr(message, "guild", None)),
                        user_id=getattr(getattr(client, "user", None), "id", None),
                    )
                    if owner_evidence.outcome == ClaimOutcome.FAILURE:
                        client.loop.create_task(execute_farm_forcedivorce(
                            client,
                            message.channel,
                            char_name,
                            "after another account claimed it (configured timing)",
                        ))
                        return True

        for farm_name in client.farm_characters:
            if not is_claim_announcement_for_character(getattr(message, "content", ""), farm_name):
                continue
            farm_claim_evidence = classify_claim_text(
                message.content,
                farm_name,
                claim_identities(getattr(message, "guild", None)),
                user_id=getattr(getattr(client, "user", None), "id", None),
            )
            if farm_claim_evidence.outcome != ClaimOutcome.SUCCESS:
                client.loop.create_task(execute_farm_forcedivorce(
                    client,
                    message.channel,
                    farm_name,
                    "after another account claimed it (configured timing)",
                ))
                return True
            break
        return False

    edited_wish_attempts = set()
    # Mudae edits a roll again for every button click on it. One claim check
    # per message is enough; repeating it halted the rolls on each edit.
    edited_wish_checked = set()

    async def process_edited_wish(message):
        """Recheck delayed wish pings without replaying roll accounting or rewards."""
        if (getattr(getattr(message, 'author', None), 'id', None) != TARGET_BOT_ID
                or not client.snipe_mode
                or message.channel.id not in {client.target_channel_id, *client.snipe_channels}
                or client.is_paused or is_maintenance_active() or is_inactive_hour()):
            return
        if not message.embeds or not is_character_embed(message.embeds[0]):
            return
        embed = message.embeds[0]
        name = embed.author.name.lower()
        if (not is_wished_by_self(message, client.user.id)
                or name in client.avoid_list or get_character_owner(embed) is not None
                or not has_claim_option(message, embed, client.claim_emojis)
                or message.id in edited_wish_attempts or message.id in edited_wish_checked
                or message.id in client.processed_claim_messages
                or _claim_coordinator.is_reserved(message.id)):
            return
        owner_id, owner_name = await detect_roll_owner(client, message)
        # One account of the profile claims a wished card (the profile's board decides it).
        if await share_profile_card(message, (owner_id, owner_name)):
            return
        self_names = {
            str(getattr(client.user, "name", "") or "").casefold(),
            str(getattr(client.user, "display_name", "") or "").casefold(),
        }
        is_external = not (owner_id == client.user.id or bool(owner_name and owner_name in self_names))
        if is_external and not snipe_owner_allowed(
                owner_id, owner_name, client.character_snipe_targets, client.snipe_ignore_users):
            return
        if is_key_mode_kakera_only() or not is_character_snipe_allowed(is_external_snipe=is_external):
            return
        # Both cached and raw updates may arrive while the claim delay is running.
        if message.id in edited_wish_attempts or message.id in edited_wish_checked:
            return
        edited_wish_attempts.add(message.id)
        try:
            BotLogger.log(f"Wish detected on edited roll: {embed.author.name}. Checking claim.", preset_name, "CLAIM")
            if not await snipe_delay_wait(client.snipe_delay):
                return
            if len(edited_wish_checked) > 1000:
                edited_wish_checked.clear()
            edited_wish_checked.add(message.id)
            if await claim_character(client, message.channel, message, is_snipe=is_external):
                client.snipe_happened = True
        finally:
            edited_wish_attempts.discard(message.id)

    def perk10_settings():
        return Perk10Settings(
            enabled=client.auto_perk10, min_spheres=client.perk10_min_spheres,
            max_characters=client.perk10_max_characters, daily_cap=client.perk10_daily_cap,
            amount=client.perk10_amount,
        )

    def perk10_games_reason():
        enabled = {kind: getattr(client, f"auto_{kind}_enabled", False) for kind in SPHERE_GAME_KINDS}
        lock = client._sphere_game_lock
        running = getattr(client, "_sphere_games_running", False) or (lock is not None and lock.locked())
        return sphere_games_pending(client.sphere_game_counts, enabled, running=running,
                                    status_seen=client._perk10_sphere_status_seen)

    def perk10_busy_reason():
        return (manual_busy_reason() or ("rolling or claiming" if claim_critical_work_pending() else None)
                or give_flow_busy_reason(skip=client.perk_upgrader))

    def auto_perk10_busy_reason():
        # Checked again between commands and right before Y: turning the switch off stops a running pass.
        if not client.auto_perk10:
            return "automatic perk 10 was turned off"
        return perk10_busy_reason()

    def own_display_names():
        user = client.user
        names = [getattr(user, "name", None), getattr(user, "display_name", None), getattr(user, "global_name", None)]
        for guild in getattr(client, "guilds", ()) or ():
            member = getattr(guild, "me", None)
            names.extend((getattr(member, "nick", None), getattr(member, "display_name", None)))
        return [name for name in dict.fromkeys(names) if name]

    def log_perk10(message, level):
        detail = message.encode("ascii", "backslashreplace").decode("ascii")
        BotLogger.log(detail, preset_name, level, client)

    def schedule_perk10(reason):
        upgrader = client.perk_upgrader
        if not client.auto_perk10 or upgrader is None or upgrader.active or client._perk10_task is not None:
            return
        client._perk10_task = client.loop.create_task(run_perk10(reason))

    async def run_perk10(reason):
        try:
            upgrader = client.perk_upgrader
            if upgrader is None:
                return
            waited = 0.0
            while client.auto_perk10 and perk10_busy_reason() is not None and waited < 180.0:
                if not await active_delay(3.0):
                    return
                waited += 3.0
            if not client.auto_perk10 or not await active_delay(2.0 + random.uniform(0.2, 1.0)):
                return
            channel = await _resolve_administrative_command_channel()
            if channel is None:
                return
            outcome = await upgrader.maybe_upgrade(
                channel, perk10_settings(), own_id=str(client.user.id), own_names=own_display_names(),
                totals=client.account_totals, prefix=client.mudae_prefix,
                games=perk10_games_reason, busy=auto_perk10_busy_reason,
            )
            if outcome.status == "skipped":
                if outcome.reason != client._perk10_last_skip:
                    client._perk10_last_skip = outcome.reason
                    log_perk10(f"Perk 10 waits: {outcome.reason} ({reason}).", "DEBUG")
            else:
                client._perk10_last_skip = None
                finish_perk10(outcome)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log_perk10(f"Perk 10 error: {error}", "ERROR")
        finally:
            client._perk10_task = None

    async def run_perk10_now():
        try:
            upgrader = client.perk_upgrader
            if upgrader is None:
                return
            channel = await _resolve_administrative_command_channel()
            if channel is None:
                log_perk10("Upgrade perk 10 now: no command channel.", "WARN")
                return
            outcome = await upgrader.upgrade_now(
                channel, perk10_settings(), own_id=str(client.user.id), own_names=own_display_names(),
                totals=client.account_totals, prefix=client.mudae_prefix,
                games=perk10_games_reason, busy=perk10_busy_reason,
            )
            if outcome.status == "ignored":
                log_perk10(f"Upgrade perk 10 now: press ignored - {outcome.reason}.", "INFO")
                return
            finish_perk10(outcome)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log_perk10(f"Upgrade perk 10 now error: {error}", "ERROR")

    def finish_perk10(outcome):
        if outcome.status == "upgraded":
            BotLogger.log(f"Totals: {client.account_totals.describe()} (after the perk-10 upgrade)", preset_name, "INFO")
        wake_status_loop()

    async def perk10_schedule_task():
        while not client.is_closed():
            schedule_perk10("schedule")
            if not await active_delay(600.0):
                if client.is_closed() or getattr(client, "_runtime_stopping", False):
                    return
                await asyncio.sleep(60.0)

    # ------------------------------------------------------------------
    # Gives to the main account ($givek / $givesp / $give). The flows live in
    # mudae_core.auto_give and mudae_core.harem_give; this only wires them.
    # ------------------------------------------------------------------
    def log_give(message, level):
        detail = message.encode("ascii", "backslashreplace").decode("ascii")
        BotLogger.log(detail, preset_name, level, client)

    def auto_give_settings():
        return AutoGiveSettings(
            give_kakera=client.auto_give_kakera, kakera_threshold=client.give_kakera_threshold,
            kakera_mode=client.give_kakera_amount_mode, kakera_daily_cap=client.give_kakera_daily_cap,
            give_spheres=client.auto_give_spheres, sphere_interval_min=client.sphere_give_interval_min,
            spheres_keep=client.spheres_keep, perk10_on=client.auto_perk10,
        )

    def harem_give_settings():
        return HaremGiveSettings.from_preset({
            "auto_give_harem": client.auto_give_harem,
            "harem_give_trigger": client.harem_give_trigger,
            "harem_give_pages": client.harem_give_pages,
            "harem_give_characters": client.harem_give_characters,
            "harem_give_value": client.harem_give_value,
            "harem_give_pages_text": client.harem_give_pages_text,
            "harem_keep_first_pages": client.harem_keep_first_pages,
            "harem_check_hours": client.harem_check_hours,
            "harem_give_daily_cap": client.harem_give_daily_cap,
        })

    def give_flow_busy_reason(skip=None, receiving_ok=False, for_rolls=False):
        """Another question-and-answer flow of this account is running (one at a time).

        ``for_rolls``: asked before an own roll batch; an alt's harem give to this
        account holds it as main_alt_coop.receiver_holds_rolls says (key mode:
        only while this account answers «Y»)."""
        flows = (
            (client.perk_upgrader, "a perk-10 upgrade is in progress"),
            (client.kakera_giver, "a kakera give is in progress"),
            (client.sphere_giver, "a sphere give is in progress"),
            (client.harem_giver, "a harem give is in progress"),
        )
        for flow, reason in flows:
            if flow is not None and flow is not skip and flow.active:
                return reason
        user_id = getattr(client.user, "id", None)
        if not receiving_ok and user_id is not None:
            receiving = main_receiving(user_id)
            if for_rolls:
                receiving = _coop.receiver_holds_rolls(client.key_mode, receiving=receiving,
                                                       confirming=main_confirming(user_id))
            if receiving:
                return "an alt account is giving harem pages to this account"
        return None

    def receiver_claiming():
        return bool(getattr(client, "is_claiming", False) or getattr(client, "pending_claim", None) is not None)

    async def hold_while_answering_give():
        """Key mode, inside a batch: wait (capped) while this main answers an alt's harem «Y»."""
        if not client.key_mode:
            return True
        user_id = getattr(client.user, "id", None)
        waited = 0.0
        while user_id is not None and main_confirming(user_id) and waited < _coop.CONFIRM_HOLD_MAX_SECONDS:
            if not await active_delay(0.2):
                return False
            waited += 0.2
        return True

    def give_busy_reason(skip=None, receiving_ok=False):
        if client.is_paused:
            return "paused"
        if receiving_ok:
            # As the main of an alt's harem give: in key mode its own rolling does not count.
            busy_rolling = _coop.receiver_busy_rolling(client.key_mode, claiming=receiver_claiming(),
                                                       rolling=claim_critical_work_pending())
        else:
            busy_rolling = claim_critical_work_pending()
        reason = manual_busy_reason() or ("rolling or claiming" if busy_rolling else None)
        if reason:
            return reason
        lock = client._sphere_game_lock
        if getattr(client, "_sphere_games_running", False) or (lock is not None and lock.locked()):
            return "a sphere game is being played"
        if client.tu_lock is not None and client.tu_lock.locked():
            return "reading $tu"
        return give_flow_busy_reason(skip=skip, receiving_ok=receiving_ok)

    def schedule_auto_give(reason):
        if not (client.auto_give_kakera or client.auto_give_spheres):
            return
        if client.kakera_giver is None or client._auto_give_task is not None:
            return
        client._auto_give_task = client.loop.create_task(run_auto_give(reason))

    async def run_auto_give(reason):
        try:
            waited = 0.0
            while give_busy_reason() is not None and waited < 180.0:
                if not await active_delay(3.0):
                    return
                waited += 3.0
            if not await active_delay(2.0 + random.uniform(0.2, 1.0)):
                return
            channel = await _resolve_administrative_command_channel()
            if channel is None:
                return
            # Kakera first, then spheres; one give at a time. Never sends $tu.
            for giver in (client.kakera_giver, client.sphere_giver):
                outcome = await giver.maybe_give(
                    channel, auto_give_settings(), own_id=str(client.user.id), own_names=own_display_names(),
                    main_id=give_receiver_id(), totals=client.account_totals, prefix=client.mudae_prefix,
                    games=perk10_games_reason, busy=lambda giver=giver: give_busy_reason(skip=giver),
                )
                if outcome.status == "skipped":
                    if outcome.reason not in ("off", client._auto_give_last_skip.get(giver.kind)):
                        log_give(f"{giver.label} waits: {outcome.reason} ({reason}).", "DEBUG")
                    client._auto_give_last_skip[giver.kind] = outcome.reason
                    continue
                client._auto_give_last_skip.pop(giver.kind, None)
                BotLogger.log(f"Totals: {client.account_totals.describe()} (after the give)", preset_name, "INFO")
                wake_status_loop()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log_give(f"Give to the main account error: {error}", "ERROR")
        finally:
            client._auto_give_task = None

    def give_receiver_id():
        """Who this account gives kakera, spheres and harem pages to.

        In a profile with several tokens the first token is the main, as for the
        main/alt claims (account_roles): an alt gives to that running main.
        "Main Account ID" is used otherwise (one token, or the main is not
        running yet). A pasted id that differs from the running main is logged once."""
        pasted = str(client.main_account_id or "").strip()
        link = getattr(client, "_account_link", None)
        if link is None or getattr(link, "account_index", 1) <= 1:
            return pasted
        main_link = _profile_accounts.main_of(link)
        user_id = getattr(main_link, "user_id", None) if main_link is not None else None
        if user_id is None:
            return pasted
        if pasted and pasted != str(user_id) and not getattr(client, "_main_id_mismatch_logged", False):
            client._main_id_mismatch_logged = True
            log_give("Main Account ID differs from this profile's first token; gives go to the first token "
                     "(the main).", "WARN")
        return str(user_id)

    def find_main_partner():
        """The running main account that receives this account's gives (give_receiver_id), when it runs here."""
        main_id = give_receiver_id()
        if not main_id:
            return None
        with _active_clients_lock:
            running = list(_active_clients)
        for other in running:
            partner = getattr(other, "_gift_partner", None)
            if other is not client and partner is not None and partner.user_id == main_id:
                return partner if partner.ready() else None
        return None

    async def answer_as_main(channel_id, text):
        """As the main account: answer an alt's $give question (runs on this account's own loop)."""
        channel = client.get_channel(int(channel_id))
        if channel is None:
            try:
                channel = await client.fetch_channel(int(channel_id))
            except Exception:
                return None
        log_give(f"Harem give: the main account answers {text} to an alt account's $give.", "INFO")
        return await guarded_send(channel, text)

    def schedule_harem_give(reason):
        giver = client.harem_giver
        if not client.auto_give_harem or giver is None or giver.active or client._harem_give_task is not None:
            return
        client._harem_give_task = client.loop.create_task(run_harem_give(reason))

    def check_harem_after_claim():
        giver = client.harem_giver
        if client.auto_give_harem and giver is not None and not giver.active:
            giver.check_soon()
            schedule_harem_give("after a claim")

    async def run_harem_give(reason):
        try:
            waited = 0.0
            while give_busy_reason() is not None and waited < 180.0:
                if not await active_delay(3.0):
                    return
                waited += 3.0
            if not await active_delay(2.0 + random.uniform(0.2, 1.0)):
                return
            channel = await _resolve_administrative_command_channel()
            if channel is None:
                return
            outcome = await client.harem_giver.maybe_give(
                channel, harem_give_settings(), own_id=str(client.user.id), own_names=own_display_names(),
                main_id=give_receiver_id(), partner=find_main_partner(), prefix=client.mudae_prefix,
                busy=lambda: give_busy_reason(skip=client.harem_giver),
            )
            if outcome.status == "skipped":
                if outcome.reason not in ("off", client._harem_give_last_skip):
                    log_give(f"Harem give waits: {outcome.reason} ({reason}).", "DEBUG")
                client._harem_give_last_skip = outcome.reason
            else:
                client._harem_give_last_skip = None
                wake_status_loop()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log_give(f"Harem give error: {error}", "ERROR")
        finally:
            client._harem_give_task = None

    async def give_schedule_task():
        """Wake every few minutes so a deferred give runs once the account is free."""
        while not client.is_closed():
            schedule_auto_give("schedule")
            schedule_harem_give("schedule")
            if not await active_delay(600.0):
                if client.is_closed() or getattr(client, "_runtime_stopping", False):
                    return
                await asyncio.sleep(60.0)

    def bot_message_text(message):
        parts = [str(getattr(message, "content", "") or "")]
        for embed in getattr(message, "embeds", ()) or ():
            parts.append(str(getattr(embed, "description", "") or ""))
            for field in getattr(embed, "fields", ()) or ():
                parts.append(str(getattr(field, "value", "") or ""))
        return "\n".join(part for part in parts if part)

    def remember_own_sphere_board(message):
        boards = client._own_sphere_board_ids
        boards[getattr(message, "id", None)] = True
        while len(boards) > 50:
            boards.pop(next(iter(boards)))

    def observe_sphere_game_result(message):
        try:
            _observe_sphere_game_result(message)
        except Exception as error:
            BotLogger.log(f"Totals parse error: {error}", preset_name, "WARN")

    def _observe_sphere_game_result(message):
        if getattr(getattr(message, "author", None), "id", None) != TARGET_BOT_ID:
            return
        message_id = getattr(message, "id", None)
        if message_id is None:
            return
        tracked = client._own_sphere_result_ids
        if message_id not in tracked:
            # Only a board this account's own game captured counts; another player's
            # result in the same channel must never move this account's stock.
            if message_id not in client._own_sphere_board_ids:
                return

        text = bot_message_text(message)
        if message_id not in tracked:
            if not parse_sphere_game_result(text).is_result:
                return
            tracked[message_id] = True
            while len(tracked) > 50:
                tracked.pop(next(iter(tracked)))

        totals = client.account_totals
        before = totals.spheres
        totals.apply_sphere_game_result(message_id, text)
        if totals.spheres != before:
            BotLogger.log(f"Totals: {totals.describe()} (from the sphere game)", preset_name, "INFO")
            schedule_perk10("sphere game result")
            schedule_auto_give("sphere game result")

    @client.event
    async def on_message_edit(before, after):
        if client.loot_automation is not None:
            client.loot_automation.on_message(after)
            return
        update_event = client._sphere_board_update_events.get(getattr(after, 'id', None))
        if update_event is not None:
            update_event.set()
        upgrader = client.perk_upgrader
        if upgrader is not None and upgrader.reader.watching(getattr(after, 'id', None)):
            upgrader.on_edit(after)
        harem_giver = client.harem_giver
        if harem_giver is not None and harem_giver.reader.watching(getattr(after, 'id', None)):
            harem_giver.on_edit(after)
        client.sphere_runtime.capture_sphere_game_bonus(after)
        observe_sphere_game_result(after)
        schedule_farm_release_after_other_claim(after, previous_message=before)
        await process_edited_wish(after)

    @client.event
    async def on_raw_reaction_add(payload):
        if client.loot_automation is not None:
            client.loot_automation.on_reaction(payload)
            return
        message_id = getattr(payload, 'message_id', None)
        if mudae_command_rejection_matches(payload, message_id, TARGET_BOT_ID):
            if client.perk_upgrader is not None:
                client.perk_upgrader.on_refused(message_id)
            for giver in (client.kakera_giver, client.sphere_giver, client.harem_giver):
                if giver is not None:
                    giver.on_refused(message_id)
            client._recent_mudae_command_rejections[message_id] = time.monotonic()
            while len(client._recent_mudae_command_rejections) > 200:
                client._recent_mudae_command_rejections.pop(next(iter(client._recent_mudae_command_rejections)))
            reject_waiter = client._mudae_command_reject_waiters.get(message_id)
            if reject_waiter is not None and not reject_waiter.done():
                reject_waiter.set_result(True)
            return
        if not mudae_command_ack_matches(payload, message_id, TARGET_BOT_ID):
            return
        if client.perk_upgrader is not None:
            client.perk_upgrader.on_ack(message_id)
        for giver in (client.kakera_giver, client.sphere_giver):
            if giver is not None:
                giver.on_ack(message_id)  # ack on its $givek / $givesp or its Y
        client._recent_mudae_command_acks[message_id] = time.monotonic()
        while len(client._recent_mudae_command_acks) > 500:
            client._recent_mudae_command_acks.pop(next(iter(client._recent_mudae_command_acks)))
        operation = getattr(client, '_rt_command_in_flight', None)
        if operation and operation.get('source') == 'manual' and operation.get('message_id') == message_id:
            apply_rt_acknowledgement(source='manual')
            return
        waiter = client._mudae_command_ack_waiters.get(message_id)
        if waiter is not None and not waiter.done():
            waiter.set_result(True)

    @client.event
    async def on_raw_message_edit(payload):
        if client.loot_automation is not None:
            return
        update_event = client._sphere_board_update_events.get(getattr(payload, 'message_id', None))
        if update_event is not None:
            update_event.set()
        # Cached edits are handled by on_message_edit with the complete message.
        if getattr(payload, 'cached_message', None) is not None:
            return
        channel_id = getattr(payload, 'channel_id', None)
        upgrader = client.perk_upgrader
        watches_page = upgrader is not None and upgrader.reader.watching(getattr(payload, 'message_id', None))
        harem_giver = client.harem_giver
        harem_page = harem_giver is not None and harem_giver.reader.watching(getattr(payload, 'message_id', None))
        data = getattr(payload, 'data', {})
        author_id = data.get('author', {}).get('id')
        check_wish = (
            client.snipe_mode and channel_id in {client.target_channel_id, *client.snipe_channels}
            and any(key in data for key in ('content', 'embeds', 'components'))
            and (author_id is None or str(author_id) == str(TARGET_BOT_ID))
        )
        if not watches_page and not harem_page and not check_wish:
            return
        try:
            channel = client.get_channel(channel_id) or await client.fetch_channel(channel_id)
            message = await channel.fetch_message(payload.message_id)
        except (discord.HTTPException, AttributeError):
            return
        if watches_page:
            upgrader.on_edit(message)
        if harem_page:
            harem_giver.on_edit(message)
        if check_wish:
            await process_edited_wish(message)

    @client.event
    async def on_command_error(ctx, error):
        if isinstance(error, commands.CommandNotFound):
            return
        BotLogger.log(f"Control command failed: {error}", preset_name, "WARN")

    def observe_manual_claim(message):
        """A claim made by hand: Mudae announces it, so the claim right is known to be used."""
        found = _manual.parse_marriage(getattr(message, "content", ""))
        if found is None:
            return
        if getattr(client, "pending_claim", None) is not None or getattr(client, "is_claiming", False):
            return
        owner, character = found
        identities = {str(name).casefold() for name in claim_identities(getattr(message, "guild", None)) if name}
        if owner.casefold() not in identities:
            return
        # A hand claim (with the claim or a hand-sent $rt) stands an open best-roll round down,
        # as a claim of the bot does (note_character_claimed).
        best_roll_board.note_claimed(preset_name, f"you claimed {character} by hand")
        if not client.claim_right_available:
            return
        client.claim_right_available = False
        BotLogger.log(f"saw your claim of {character} - claim marked used", preset_name, "INFO", client)

    def observe_manual_activity(message):
        author_id = getattr(getattr(message, "author", None), "id", None)
        channel_id = getattr(getattr(message, "channel", None), "id", None)
        user_id = getattr(client.user, "id", None)
        if author_id is None or channel_id is None or user_id is None:
            return
        if not is_bot_command_channel(channel_id):
            return
        if author_id == TARGET_BOT_ID:
            client.manual_watch.on_bot_reply(channel_id)
            observe_manual_claim(message)
            return
        if author_id != user_id:
            return

        message_id = getattr(message, "id", None)
        content = getattr(message, "content", "") or ""
        if client.app_sends.is_app_message(message_id, channel_id, content):
            return
        kind, word = _manual.classify_command(content, client.mudae_prefix, client.roll_command)
        if kind is None:
            return
        client.manual_watch.begin(kind, word, channel_id, message_id, content)
        if kind == _manual.ANSWER:
            return

        total = None
        if kind in _manual.SPHERE_CHANGING:
            total = TOTAL_SPHERES
        elif kind in _manual.KAKERA_CHANGING:
            total = TOTAL_KAKERA
        if total is not None:
            client.account_totals.set_total(total, None, SOURCE_MANUAL)
            line = _manual.saw_command_line(word, f"{total} unknown until the next $tu")
            BotLogger.log(line, preset_name, "INFO", client)
        else:
            BotLogger.log(_manual.saw_command_line(word), preset_name, "DEBUG", client)

    @client.event
    async def on_message(message):
        if client.loot_automation is None:
            update_dynamic_thresholds()
            observe_roll_command_message(message)
            observe_manual_rt_command(message)
            observe_shared_tu_resets(message)
            if not capture_tu_response(message):
                capture_manual_tu_response(message)
            observe_dk_reply(message)
            if client.sphere_runtime.capture_sphere_game_response(message):
                remember_own_sphere_board(message)
            client.sphere_runtime.capture_sphere_game_bonus(message)
            observe_sphere_game_result(message)
            upgrader = client.perk_upgrader
            if upgrader is not None and (upgrader.active or upgrader.reader.active) and message.author.id == TARGET_BOT_ID:
                try:
                    upgrader.on_message(message, bot_message_text(message))
                except Exception as error:
                    log_perk10(f"Perk 10 message error: {error}", "WARN")
            if message.author.id == TARGET_BOT_ID:
                try:
                    for giver in (client.kakera_giver, client.sphere_giver):
                        if giver is not None and giver.active:
                            giver.on_message(message, bot_message_text(message))
                    harem_giver = client.harem_giver
                    if harem_giver is not None and (harem_giver.active or harem_giver.reader.active):
                        harem_giver.on_message(message, bot_message_text(message))
                except Exception as error:
                    log_give(f"Give message error: {error}", "WARN")
        try:
            observe_manual_activity(message)
        except Exception as error:
            detail = str(error).encode("ascii", "backslashreplace").decode("ascii")
            BotLogger.log(f"Manual command tracking error: {detail}", preset_name, "WARN", client)
        if client.loot_automation is not None:
            client.loot_automation.on_message(message)
            if not client.is_paused:
                await client.process_commands(message)
            return
        is_roll = (message.channel.id == client.target_channel_id)
        is_snipe = (client.snipe_mode and message.channel.id in client.snipe_channels)
        is_kakera_snipe_channel = (
            client.kakera_reaction_snipe_mode_active
            and message.channel.id in client.kakera_snipe_channels
        )

        if message.author.id != TARGET_BOT_ID or not (is_roll or is_snipe or is_kakera_snipe_channel):
            if not client.is_paused and client.rolling_enabled: await client.process_commands(message)
            return

        if is_roll and process_roll_limit_message(message):
            return
        record_claim_text_evidence(message)
        process_claim_cooldown_message(message)
        process_kakera_reaction_cooldown_message(message)
        schedule_mudae_emoji_asset_cache(client, message)

        kakera_result = parse_kakera_result(
            message.content,
            claim_identities(getattr(message, 'guild', None)),
        )
        if kakera_result is not None:
            resolve_kakera_result_waiters(kakera_result.emoji_name, kakera_result.amount)
            confirmed_cost = confirm_kakera_power_click(kakera_result.emoji_name)
            if confirmed_cost is not None:
                if kakera_result.emoji_name.rstrip("2").casefold() == "kakerad":
                    # Dark outcomes can refund power through a consolation prize.
                    # Reconcile the estimate with Mudae's authoritative status.
                    request_status_refresh(
                        {"power"}, reason="dark-kakera-result", urgent=True,
                    )
                if kakera_result.emoji_name.rstrip("2").casefold() == "kakerac":
                    client._confirmed_kakera_c_bonus_until = time.monotonic() + 10.0
                    client._confirmed_kakera_c_discount_until = time.monotonic() + 10.0
                    client._confirmed_kakera_c_discount_channel_id = message.channel.id
                remaining = get_current_dk_power()
                BotLogger.log(
                    f"Kakera result confirmed (+{kakera_result.amount}); "
                    f"committed {confirmed_cost}% power (Estimated Pw: {remaining}%).",
                    preset_name,
                    "KAKERA",
                )
        elif (
            message.channel.id == client._confirmed_kakera_c_discount_channel_id
            and re.search(r"\(\s*\$k\s*\)", message.content or "", re.IGNORECASE)
        ):
            # A different account's result breaks attribution of anonymous
            # follow-up bonus lines in this shared channel.
            client._confirmed_kakera_c_discount_until = 0.0

        if (
            message.content and not message.embeds
            and message.channel.id == client._confirmed_kakera_c_discount_channel_id
            and time.monotonic() < client._confirmed_kakera_c_discount_until
            and chaos_kakera_discount_reported(message.content)
            and (
                kakera_result is not None
                and kakera_result.emoji_name.rstrip("2").casefold() == "kakerac"
                or not re.search(r"\(\s*\$k\s*\)", message.content, re.IGNORECASE)
            )
        ):
            consume_chaos_kakera_discount()

        if message.content and "under maintenance" in message.content.lower():
            m_match = re.search(REGEX_PATTERNS["MAINTENANCE"], message.content, re.IGNORECASE)
            m_mins = 10
            if m_match and m_match.group(1):
                try:
                    m_mins = int(m_match.group(1))
                except ValueError:
                    pass
            client.maintenance_until = datetime.datetime.now(timezone.utc) + datetime.timedelta(minutes=m_mins)
            clear_pending_mk_roll(reason="mudae-maintenance")
            release_roll_count_reconciliation(client)
            client.interrupt_rolling = True
            client._roll_interrupt_reason = "maintenance"
            request_status_refresh(reason="mudae-maintenance", urgent=True)
            BotLogger.log(f"Mudae is under maintenance! Pausing for {m_mins} minutes.", preset_name, "ERROR")
            return

        if is_maintenance_active(): return
        if client.is_paused:
            return

        if getattr(client, '_post_maintenance_inactivity_needed', False):
            if client.humanization_enabled and client.humanization_inactivity_seconds > 0:
                now_utc = datetime.datetime.now(timezone.utc)
                last_seen = getattr(client, '_post_maint_last_msg_utc', None)
                client._post_maint_last_msg_utc = now_utc
                if last_seen is None: return
                gap = (now_utc - last_seen).total_seconds()
                if gap < client.humanization_inactivity_seconds: return
                BotLogger.log(f"Post-maintenance: Channel inactive for {gap:.0f}s. Resuming.", preset_name, "INFO")
            client._post_maintenance_inactivity_needed = False

        if message.components:
            for comp in message.components:
                for btn in comp.children:
                    if hasattr(btn.emoji, 'name') and btn.emoji.name == '🕯️':
                        client.loop.create_task(handle_birthday_candle(message))
                        break

        if is_inactive_hour(): return

        character_roll_origin = None
        if message.embeds and is_character_embed(message.embeds[0]):
            if message.id in client._classified_mk_roll_messages:
                BotLogger.log(
                    f"Roll context duplicate ignored: mk-self message={message.id}.",
                    preset_name,
                    "DEBUG",
                    client,
                )
                return
            pending_mk = getattr(client, "_pending_mk_roll", None)
            interaction = (
                getattr(message, "interaction_metadata", None)
                or getattr(message, "interaction", None)
            )
            interaction_user = getattr(interaction, "user", None)

            async def process_correlated_mk(*, is_mk_roll):
                remember_classified_mk_roll(message.id)
                BotLogger.log(
                    f"Roll context: mk-self (generation={pending_mk.generation}, message={message.id}).",
                    preset_name,
                    "DEBUG",
                    client,
                )
                await claim_character(
                    client,
                    message.channel,
                    message,
                    is_kakera=True,
                    is_mk_roll=is_mk_roll,
                )

            if await client.roll_command_correlation.route_pending_mk_response(
                operation=pending_mk,
                channel_id=message.channel.id,
                message_id=message.id,
                created_at_utc=getattr(message, "created_at", None),
                interaction_owner_id=getattr(interaction_user, "id", None),
                interaction_command_name=interaction_command_name(interaction),
                handler=process_correlated_mk,
            ):
                return
            character_roll_origin = await detect_roll_origin(client, message)

        schedule_farm_release_after_other_claim(message)

        # A card wished by any account of the profile (whoever rolled it), or another
        # player's roll that two or more accounts may snipe: one account of the profile claims it.
        profile_card_shared = False
        if character_roll_origin is not None:
            profile_card_shared = await share_profile_card(message, character_roll_origin)

        if character_roll_origin is not None and (getattr(client, _alt_claim.SETTING, False) or smart_mode_on()
                                                  or alt_handoff_on()):
            # An alt's own roll: the main (or another alt) may take it. Kakera on the roll is still
            # collected below; a card left to the main is marked processed.
            # Key mode: the offer opens now, but the main decides beside this account's
            # own handling (the board keeps this account's claim paths off the card).
            await offer_own_roll_to_main(message, character_roll_origin,
                                         background=not _coop.handoff_wait_inline(client.key_mode))
        if character_roll_origin is not None and alt_handoff_on():
            await offer_own_roll_to_alts(message, character_roll_origin)

        if client.main_account_id and _side_roll_coordinator.handoff_for_side(_account_link_key(client)) is None:
            try: main_id = int(client.main_account_id)
            except ValueError: main_id = None
            # A main running here in this channel is decided by share_profile_card above;
            # this path stays for a pasted Main Account ID that does not run in this app.
            if (main_id is not None and message.embeds and not profile_card_shared
                    and not main_runs_in_channel(main_id, message.channel.id)):
                embed_ma = message.embeds[0]
                if is_character_embed(embed_ma) and is_wished_by_self(message, main_id):
                    c_name = embed_ma.author.name.lower()
                    if c_name not in client.avoid_list and has_claim_option(message, embed_ma, client.claim_emojis):
                        already_in_progress = claim_held_elsewhere(message.id)
                        if not already_in_progress and is_character_snipe_allowed(is_external_snipe=True):
                            BotLogger.log(f"Main Account Sync (wished by Main): {c_name}! Priority claiming.", preset_name, "CLAIM")
                            if not await active_delay(0.1 + random.uniform(0.01, 0.05)): return
                            if await claim_character(client, message.channel, message, is_snipe=True): return

        if message.content and not message.embeds and client.rolling_enabled:
            m_bonus = re.search(REGEX_PATTERNS["EXTRA_ROLLS"], message.content)
            bonus_from_confirmed_kakera_c = (
                time.monotonic() <= client._confirmed_kakera_c_bonus_until
            )
            bonus_from_event_card = (
                time.monotonic() <= getattr(client, "_free_event_bonus_until", 0.0)
            )
            if (m_bonus and bonus_from_confirmed_kakera_c
                    and (time.time() - getattr(client, '_last_kakera_click_ts', 0)) <= 10):
                bonus_amt = int(m_bonus.group(1))
                client._confirmed_kakera_c_bonus_until = 0.0
                client.rolls_left += bonus_amt
                client._local_extra_rolls_pending += bonus_amt
                BotLogger.log(f"Gained +{bonus_amt} extra rolls from Kakera! rolls_left is now {client.rolls_left}.", preset_name, "KAKERA")
                wake_status_loop()
            elif m_bonus and bonus_from_event_card:
                bonus_amt = int(m_bonus.group(1))
                client._free_event_bonus_until = 0.0
                client.rolls_left += bonus_amt
                client._local_extra_rolls_pending += bonus_amt
                BotLogger.log(f"Gained +{bonus_amt} extra rolls from an event card! rolls_left is now {client.rolls_left}.", preset_name, "INFO")
                wake_status_loop()

        if not message.embeds: return
        embed = message.embeds[0]

        if (
            message.components
            and has_purple_kakera_button(message.components)
            and not client.collect_purple_kakera
        ):
            BotLogger.log(
                "Post-claim Purple Kakera skipped: Collect Purple Kakera is disabled, ordinary purple still follows the selected colours.",
                preset_name,
                "DEBUG",
                client,
            )

        if not is_character_embed(embed):
            if client.kakera_reaction_snipe_mode_active and message.id not in client.kakera_reaction_sniped_messages:
                all_k = get_all_collectible_kakera_emojis()
                has_btn = has_collectible_kakera_button(message.components, all_k)
                if has_btn:
                    if client.kakera_reaction_snipe_targets or client.snipe_ignore_users:
                        owner_id, owner_name = await detect_roll_owner(client, message)
                        if not snipe_owner_allowed(
                                owner_id, owner_name,
                                client.kakera_reaction_snipe_targets, client.snipe_ignore_users):
                            return
                    remember_kakera_snipe_event(message.id)
                    if not await active_delay(client.kakera_reaction_snipe_delay_value + random.uniform(0.05, 0.25)): return
                    await claim_character(client, message.channel, message, is_kakera=True, is_snipe=True)
            return

        # Event cards cost no claim, so they are taken whatever the claim,
        # value or wish rules say.
        if client.auto_free_claim_enabled and is_free_event(embed):
            c_name = embed.author.name.lower()
            if c_name not in client.avoid_list and not _claim_coordinator.is_reserved(message.id):
                BotLogger.log(f"Free event card detected: {c_name}", preset_name, "CLAIM")
                if await claim_character(client, message.channel, message, is_free_claim=True):
                    return

        if client.auto_free_claim_enabled and has_free_claim_button(message.components, client.claim_emojis):
            c_name = embed.author.name.lower()
            if c_name not in client.avoid_list and not _claim_coordinator.is_reserved(message.id):
                BotLogger.log(f"Free Claim: green claim button detected for {c_name}.", preset_name, "CLAIM")
                if await claim_character(client, message.channel, message, is_free_claim=True):
                    return

        owner_id, owner_name, origin_command, origin_message_id, origin_mode, *origin_rest = character_roll_origin
        origin_entry = origin_rest[0] if origin_rest else None
        self_names = {
            str(getattr(client.user, "name", "") or "").casefold(),
            str(getattr(client.user, "display_name", "") or "").casefold(),
        }
        is_self_roll = owner_id == client.user.id or bool(owner_name and owner_name in self_names)
        main_handoff = _side_roll_coordinator.handoff_for_main(_account_link_key(client))
        if main_handoff is not None and not is_self_roll and main_handoff.is_side_roll(owner_id, message.channel.id):
            await judge_side_roll_for_main(main_handoff, message)
            return
        side_handoff = _side_roll_coordinator.handoff_for_side(_account_link_key(client))
        if side_handoff is not None and is_self_roll and message.channel.id == side_handoff.channel_id:
            await process_own_roll_for_main(side_handoff, message)
            return
        roll_context = "normal-self" if is_self_roll else "external"
        BotLogger.log(
            f"Roll context: {roll_context} (command={origin_command or 'unknown'}, message={message.id}).",
            preset_name,
            "DEBUG",
            client,
        )
        if (
            origin_entry is not None
            and getattr(origin_entry, "automation_owned", False)
            and getattr(origin_entry, "command_name", "") != "mk"
        ):
            origin_cycle_id = getattr(origin_entry, "logical_roll_cycle_id", None)
            affected_cycle_id = successor_roll_cycle_id(origin_cycle_id)
            pending_token = getattr(origin_entry, "token", None)
            roll_anchor = getattr(client, "roll_reset_anchor", None)
            reanchored = False
            if roll_anchor is not None and affected_cycle_id is not None:
                if not roll_cycle_matches_anchor_lineage(roll_anchor, affected_cycle_id):
                    reanchored = True
            expected_boundary = getattr(origin_entry, "expected_reset_boundary_utc", None) or getattr(client, "roll_reset_at_utc", None)
            result_created_at = getattr(message, "created_at", None)
            target_cycle = client.current_roll_cycle_id if reanchored else (affected_cycle_id or getattr(client, "current_roll_cycle_id", None))
            target_state = get_normal_roll_cycle_state(client, target_cycle) if target_cycle is not None else None

            # Supersession check: if target cycle received an authoritative /tu at or after this result's creation time,
            # that snapshot already accounts for this roll's consumption.
            is_superseded = False
            if (
                target_state is not None
                and target_state.last_authoritative_at_utc is not None
                and result_created_at is not None
                and result_created_at <= target_state.last_authoritative_at_utc
            ):
                is_superseded = True

            if is_superseded:
                resolve_pending_boundary_roll_and_rearm(
                    client,
                    affected_cycle_id,
                    pending_token,
                    _schedule_owned_normal_action_callback,
                )
            elif is_roll_result_cross_boundary_ambiguous(
                origin_entry,
                result_created_at,
                expected_boundary,
            ):
                was_pending_boundary_origin = resolve_pending_boundary_roll_uncertainty(
                    client,
                    affected_cycle_id,
                    pending_token,
                )
                if reanchored:
                    if target_cycle is not None:
                        add_roll_cycle_uncertainty(
                            client,
                            target_cycle,
                            ("result-after-reanchor", pending_token),
                            reason="cross-cycle-result-after-reanchor",
                        )
                        if target_state is not None:
                            record_ambiguous_normal_roll_consumption(
                                client,
                                target_cycle,
                                pending_token,
                            )
                        request_roll_count_reconciliation(target_cycle)
                else:
                    if target_cycle is not None:
                        if pending_token is not None and was_pending_boundary_origin:
                            add_roll_cycle_uncertainty(
                                client,
                                target_cycle,
                                ("confirmed-boundary-result", pending_token),
                                reason="cross-cycle-roll-result-race",
                            )
                        else:
                            add_roll_cycle_uncertainty(client, target_cycle, "cross-cycle-roll-result-race", reason="cross-cycle-roll-result-race")
                        if target_state is not None:
                            record_ambiguous_normal_roll_consumption(
                                client,
                                target_cycle,
                                pending_token,
                            )
                        request_roll_count_reconciliation(target_cycle)
                    else:
                        client.cross_cycle_roll_count_uncertain = True
                        client._roll_batch_deferred_status_fields.add("rolls")
                        mark_status_dirty(client, {"rolls"}, reason="cross-cycle-roll-result-race")
                BotLogger.log(
                    "Roll result straddled reset boundary; next cycle roll count marked uncertain.",
                    preset_name, "DEBUG", client
                )
            else:
                # Result arrived cleanly before boundary
                resolve_pending_boundary_roll_and_rearm(
                    client,
                    affected_cycle_id,
                    pending_token,
                    _schedule_owned_normal_action_callback,
                )
        if client.rolling_enabled and client.is_actively_rolling and is_self_roll:
            client._rolls_received += 1
            desc = embed.description or ""
            # The key cap is server-configurable, so the notice may report any
            # amount (1,000, 2,200, ...); only the surrounding wording is
            # stable. The amount itself is never parsed into keys, discounts,
            # or ownership signals.
            if client.pause_on_key_limit and not client.key_limit_hit and re.search(REGEX_PATTERNS["KEY_LIMIT"], desc, re.IGNORECASE):
                client.interrupt_rolling = True
                client._roll_interrupt_reason = "key-limit"
                pause_seconds = 3600 + random.randint(0, 600)
                generation, pause_line = start_key_limit_pause(client, pause_seconds, account=preset_name)
                BotLogger.log(pause_line, preset_name, "ERROR")
                async def _key_limit_recovery():
                    await asyncio.sleep(pause_seconds)
                    finish_key_limit_pause("the hour is over", generation)
                client.loop.create_task(_key_limit_recovery())
                # The notice roll itself still carries collectible Kakera and
                # spheres, so processing continues instead of returning early.

            c_name = embed.author.name.lower()
            series = desc.splitlines()[0].lower() if desc else ""
            k_val = 0
            m_k = re.search(REGEX_PATTERNS["KAKERA_VALUE"], desc)
            if m_k: k_val = int(re.sub(r"[^\d]", "", m_k.group(1)))

            claims_r, likes_r = parse_mudae_ranks(desc)
            is_ranked = (client.max_claim_rank > 0 and 0 < claims_r <= client.max_claim_rank) or (client.max_like_rank > 0 and 0 < likes_r <= client.max_like_rank)
            is_series_wl = await series_wishlist_matches(message, series)
            is_wl = c_name in client.wishlist or is_series_wl or is_wished_by_self(message, client.user.id) or is_ranked
            is_avoided = c_name in client.avoid_list

            in_panic_hour = False
            if client.next_claim_reset_at_utc:
                now_utc = datetime.datetime.now(timezone.utc)
                claim_reset_mins = (client.next_claim_reset_at_utc - now_utc).total_seconds() / 60.0
                if claim_reset_mins <= getattr(client, 'panic_roll_minutes', 5) or claim_reset_mins <= 60:
                    in_panic_hour = True

            process = True
            hybrid_window = getattr(client, 'enable_hybrid_panic_claim', False) and in_panic_hour
            # A roll that meets this account's own rules is claimed at once, as
            # outside the panic window; only the rest waits for the batch end.
            meets_own_minimum = not is_avoided and (is_wl or k_val >= client.current_min_kakera_for_roll_claim)
            use_hybrid = hybrid_defers_roll(hybrid_window, meets_own_minimum)
            basic_panic_fallback = basic_panic_claim_fallback_active()

            if getattr(client, "claim_best_when_nothing_qualifies", False):
                # Claim the best roll when nothing meets the minimum: the same tests
                # as the claim paths below decide whether this roll qualified.
                hybrid_rank = getattr(client, 'hybrid_panic_instant_claim_max_rank', 200)
                qualifies = not is_avoided and (
                    is_wl
                    or k_val >= client.current_min_kakera_for_roll_claim
                    or (use_hybrid and basic_panic_fallback)
                    or (use_hybrid and k_val >= getattr(client, 'hybrid_panic_instant_claim_min_kakera', 300))
                    or (use_hybrid and hybrid_rank > 0 and ((0 < claims_r <= hybrid_rank) or (0 < likes_r <= hybrid_rank)))
                )
                try:
                    note_best_roll(message, embed.author.name.strip(), k_val, qualifies, is_avoided)
                except Exception as e:
                    BotLogger.log(f"Best roll tracking error: {e}", preset_name, "WARN", client)

            if use_hybrid:
                is_instant_kakera = (k_val >= getattr(client, 'hybrid_panic_instant_claim_min_kakera', 300))
                is_instant_rank = False
                max_rank = getattr(client, 'hybrid_panic_instant_claim_max_rank', 200)
                if max_rank > 0:
                    is_instant_rank = ((0 < claims_r <= max_rank) or (0 < likes_r <= max_rank))

                is_high_value = (is_wl or is_instant_kakera or is_instant_rank)

                already_in_progress = claim_held_elsewhere(message.id)

                if is_high_value and not is_avoided and has_claim_option(message, embed, client.claim_emojis) and not already_in_progress and not client.claim_right_available:
                    BotLogger.log(
                        f"Hybrid Smart Claim: skipped {c_name} because no normal claim right is available; $rt is not consumed by Hybrid mode.",
                        preset_name,
                        "INFO",
                    )
                elif is_high_value and not is_avoided and has_claim_option(message, embed, client.claim_emojis) and not already_in_progress:
                    if is_key_mode_kakera_only():
                        pass
                    else:
                        client.interrupt_rolling = True
                        client._roll_interrupt_reason = "claim-attempt"
                        BotLogger.log(f"Hybrid Smart Instant Claim triggered for {c_name} ({k_val} ka)!", preset_name, "CLAIM")
                        if client.reactive_snipe_delay > 0:
                            if not await active_delay(client.reactive_snipe_delay + random.uniform(0.05, 0.25)): return
                        if await claim_character(client, message.channel, message, kakera_value=k_val, allow_rt=False):
                            process = False
                elif (basic_panic_fallback or k_val >= client.current_min_kakera_for_roll_claim) and not is_avoided:
                    client.collected_rolls.append(message)

                # Hybrid panic still needs real-time Kakera handling. The
                # post-roll backlog above is only for character claims.
                all_k = get_all_collectible_kakera_emojis()
                has_btn = has_collectible_kakera_button(message.components, all_k)
                if has_btn:
                    has_purple = purple_selected_for_any_context() and has_purple_kakera_button(message.components)
                    if getattr(client, 'immediate_kakera_click', True):
                        d_min, d_max = client.reactive_kakera_delay_range
                        if d_max > 0 and not await active_delay(random.uniform(d_min, d_max)): return
                        await claim_character(client, message.channel, message, is_kakera=True)
                        schedule_kakera_share(message)  # what this account left
                    else:
                        if has_purple:
                            d_min, d_max = client.reactive_kakera_delay_range
                            if d_max > 0 and not await active_delay(random.uniform(d_min, d_max)): return
                            await claim_character(client, message.channel, message, is_kakera=True, is_purple_only=True)
                        queue_collected_kakera_roll(message)
                else:
                    # Nothing this account may click: another account of the profile may.
                    schedule_kakera_share(message)
            else:
                refresh_predicted_claim_and_rt()
                if not client.claim_right_available and not client.rt_available:
                    is_val = k_val >= client.current_min_kakera_for_roll_claim
                    if (is_wl or is_val) and not is_avoided and has_claim_option(message, embed, client.claim_emojis):
                        if getattr(client, 'is_timing_mode_active', False):
                            if message.id not in {getattr(item, "id", None) for item in client.collected_rolls}:
                                client.collected_rolls.append(message)
                            BotLogger.log(f"Smart Timing: Saved {c_name} for claim at reset.", preset_name, "CLAIM")
                        else:
                            t_to_r = (client.next_claim_reset_at_utc - datetime.datetime.now(timezone.utc)).total_seconds() if client.next_claim_reset_at_utc else 999
                            if 0 < t_to_r <= 15:
                                BotLogger.log(f"Claim reset is in {t_to_r:.1f}s. Waiting for reset...", preset_name, "INFO")
                                if message.id not in {getattr(item, "id", None) for item in client.collected_rolls}:
                                    client.collected_rolls.append(message)
                                client._claim_reset_rolls_pending = True
                                client.interrupt_rolling = True
                                client._roll_interrupt_reason = "claim-reset-boundary"
                                if not await active_delay(t_to_r + 0.2): return
                                request_status_refresh({"claim"}, reason="near-claim-reset-boundary", urgent=True)
                                return
                            # Say why a matching roll was left alone; a silent
                            # skip looks like the bot never saw the character.
                            reset_text = (
                                f"in {t_to_r / 60.0:.0f}m"
                                if client.next_claim_reset_at_utc and t_to_r > 0
                                else "after the next $tu"
                            )
                            BotLogger.log(
                                f"Not claiming {c_name}: claim is already used, it comes back {reset_text}.",
                                preset_name,
                                # The profile hand-off logs the one line for this roll.
                                "DEBUG" if handoff_explains(message.id, message.channel.id) else "CLAIM",
                            )
                elif not getattr(client, 'enable_reactive_self_snipe', True):
                    client.collected_rolls.append(message)
                else:
                    is_val = k_val >= client.current_min_kakera_for_roll_claim or valuable_rt_wants(k_val)
                    already_in_progress = claim_held_elsewhere(message.id)
                    if (is_wl or is_val) and not is_avoided and has_claim_option(message, embed, client.claim_emojis) and not already_in_progress:
                        can_spend_rt = restore_rule_now()[0] and can_spend_restore_on_character(
                            k_val,
                            restore_min_kakera(),
                            is_wl,
                            client.rt_ignore_min_kakera_for_wishlist,
                        )
                        if (
                            is_key_mode_kakera_only()
                            or (not client.claim_right_available and not can_spend_rt)
                        ):
                            if not is_key_mode_kakera_only() and not client.claim_right_available:
                                log_rt_not_used(message.id, c_name, k_val, restore_skip_reason(
                                    auto_rt_enabled=client.auto_rt_enabled, rt_available=client.rt_available,
                                    kakera_value=k_val, restore_minimum=restore_min_kakera(),
                                    is_wishlist_target=is_wl,
                                    restore_for_wishlist=client.rt_ignore_min_kakera_for_wishlist,
                                    valuable_rt=getattr(client, "rt_valuable_roll_enabled", False)))
                        else:
                            client.interrupt_rolling = True
                            client._roll_interrupt_reason = "claim-attempt"
                            BotLogger.log(f"Real-time Claim: Halting rolls for claim attempt on {c_name}", preset_name, "CLAIM")
                            if client.reactive_snipe_delay > 0:
                                if not await active_delay(client.reactive_snipe_delay + random.uniform(0.05, 0.25)): return
                            if await claim_character(client, message.channel, message, kakera_value=k_val):
                                process = False
                    elif (is_wl or is_val) and not is_avoided and not already_in_progress:
                        unlisted_emoji = unlisted_claim_button_emoji(message, embed, client.claim_emojis)
                        if unlisted_emoji:
                            BotLogger.log(
                                f"Not claiming {c_name}: its claim button {unlisted_emoji} is not in your Claim Emojis.",
                                preset_name,
                                "WARN",
                            )

                all_k = get_all_collectible_kakera_emojis()
                has_btn = has_collectible_kakera_button(message.components, all_k)
                if has_btn:
                    has_purple = purple_selected_for_any_context() and has_purple_kakera_button(message.components)
                    if getattr(client, 'immediate_kakera_click', True):
                        d_min, d_max = client.reactive_kakera_delay_range
                        if d_max > 0 and not await active_delay(random.uniform(d_min, d_max)): return
                        await claim_character(client, message.channel, message, is_kakera=True)
                        schedule_kakera_share(message)  # what this account left
                    else:
                        if has_purple:
                            d_min, d_max = client.reactive_kakera_delay_range
                            if d_max > 0 and not await active_delay(random.uniform(d_min, d_max)): return
                            await claim_character(client, message.channel, message, is_kakera=True, is_purple_only=True)
                        queue_collected_kakera_roll(message)
                else:
                    # Nothing this account may click: another account of the profile may.
                    schedule_kakera_share(message)
        else:
            c_name = embed.author.name.lower()
            process = True

            # Determine roll owner
            client_names = {
                str(getattr(client.user, 'name', '') or '').lower(),
                str(getattr(client.user, 'display_name', '') or '').lower(),
            }
            is_manual_self_roll = owner_id == client.user.id or bool(owner_name and owner_name in client_names)
            if process and is_manual_self_roll and client.enable_reactive_self_snipe:
                desc = embed.description or ""
                series = desc.splitlines()[0].lower() if desc else ""
                k_val = 0
                m_k = re.search(REGEX_PATTERNS["KAKERA_VALUE"], desc)
                if m_k: k_val = int(re.sub(r"[^\d]", "", m_k.group(1)))
                claims_r, likes_r = parse_mudae_ranks(desc)
                is_ranked = (client.max_claim_rank > 0 and 0 < claims_r <= client.max_claim_rank) or (client.max_like_rank > 0 and 0 < likes_r <= client.max_like_rank)
                is_series_wl = await series_wishlist_matches(message, series, known_self_roll=True)
                is_wanted = c_name in client.wishlist or is_series_wl or is_wished_by_self(message, client.user.id) or is_ranked or k_val >= client.current_min_kakera_for_roll_claim or valuable_rt_wants(k_val)
                is_avoided = c_name in client.avoid_list
                already_in_progress = claim_held_elsewhere(message.id)
                if is_wanted and not is_avoided and has_claim_option(message, embed, client.claim_emojis) and not already_in_progress:
                    is_wl_self = c_name in client.wishlist or is_series_wl or is_wished_by_self(message, client.user.id) or is_ranked
                    can_spend_rt = restore_rule_now()[0] and can_spend_restore_on_character(
                        k_val,
                        restore_min_kakera(),
                        is_wl_self,
                        client.rt_ignore_min_kakera_for_wishlist,
                    )
                    if not client.claim_right_available and not can_spend_rt and not is_key_mode_kakera_only():
                        log_rt_not_used(message.id, c_name, k_val, restore_skip_reason(
                            auto_rt_enabled=client.auto_rt_enabled, rt_available=client.rt_available,
                            kakera_value=k_val, restore_minimum=restore_min_kakera(),
                            is_wishlist_target=is_wl_self,
                            restore_for_wishlist=client.rt_ignore_min_kakera_for_wishlist,
                            valuable_rt=getattr(client, "rt_valuable_roll_enabled", False)))
                    if (
                        not is_key_mode_kakera_only()
                        and is_character_snipe_allowed(is_external_snipe=False)
                        and (client.claim_right_available or can_spend_rt)
                    ):
                        BotLogger.log(f"Manual Self-Roll Claim: {c_name} ({k_val} ka)", preset_name, "CLAIM")
                        if client.reactive_snipe_delay > 0:
                            if not await active_delay(client.reactive_snipe_delay + random.uniform(0.05, 0.25)): return
                        if await claim_character(client, message.channel, message, kakera_value=k_val):
                            process = False

            # Own rolls collect Kakera independently of other-user snipe toggle.
            kakera_task = None
            allow_kakera = is_manual_self_roll or client.kakera_reaction_snipe_mode_active
            if (allow_kakera and not is_manual_self_roll and _coop.skip_own_snipe_of_sibling_roll(
                    getattr(client, "accounts_share_kakera_reacts", False), roll_owner_is_sibling(owner_id))):
                # "Main and alts take each other's kakera": the roller decides first,
                # then the share board picks one account; never a second click here.
                allow_kakera = False
            if (is_manual_self_roll and message.id not in client.kakera_reaction_sniped_messages
                    and not has_collectible_kakera_button(message.components, get_all_collectible_kakera_emojis())):
                schedule_kakera_share(message)
            if allow_kakera and message.id not in client.kakera_reaction_sniped_messages:
                 all_k = get_all_collectible_kakera_emojis()
                 has_btn = has_collectible_kakera_button(message.components, all_k)
                 if has_btn:
                    # Purple Kakera obeys the target list exactly like every
                    # other colour; only the roll owner's own rolls bypass it.
                    target_ok = is_manual_self_roll or snipe_owner_allowed(
                        owner_id, owner_name,
                        client.kakera_reaction_snipe_targets, client.snipe_ignore_users)
                    if target_ok:
                        remember_kakera_snipe_event(message.id)
                        reaction_delay = 0 if is_manual_self_roll else client.kakera_reaction_snipe_delay_value

                        async def collect_roll_kakera():
                            if reaction_delay > 0 and not await active_delay(reaction_delay): return
                            await claim_character(
                                client,
                                message.channel,
                                message,
                                is_kakera=True,
                                is_snipe=not is_manual_self_roll,
                            )
                            if is_manual_self_roll:
                                schedule_kakera_share(message)  # what this account left

                        # The Kakera delay and its click confirmation run beside
                        # the character snipe, so a contested claim never waits
                        # for them.
                        kakera_task = asyncio.ensure_future(collect_roll_kakera())

            try:
                # Target validation for character sniping
                is_snipe_target_ok = owner_id == client.user.id or snipe_owner_allowed(
                    owner_id, owner_name, client.character_snipe_targets, client.snipe_ignore_users)

                if is_snipe_target_ok:
                    if process and client.series_snipe_mode and client.series_wishlist:
                        desc = embed.description or ""
                        series = desc.splitlines()[0].lower() if desc else ""
                        is_avoided = c_name in client.avoid_list
                        already_in_progress = claim_held_elsewhere(message.id)
                        is_series_wl = await series_wishlist_matches(
                            message,
                            series,
                            known_self_roll=is_manual_self_roll,
                        )
                        if is_series_wl and not is_avoided and has_claim_option(message, embed, client.claim_emojis) and not already_in_progress:
                            is_external_series_roll = not is_manual_self_roll
                            if is_key_mode_kakera_only() or not is_character_snipe_allowed(is_external_snipe=is_external_series_roll): pass
                            else:
                                if not await snipe_delay_wait(client.series_snipe_delay): return
                                if await claim_character(client, message.channel, message, is_snipe=is_external_series_roll):
                                     client.series_snipe_happened = True; process = False

                    claims_r, likes_r = parse_mudae_ranks(embed.description or "")
                    is_ranked = (client.max_claim_rank > 0 and 0 < claims_r <= client.max_claim_rank) or (client.max_like_rank > 0 and 0 < likes_r <= client.max_like_rank)
                    is_on_wishlist = c_name in client.wishlist or is_wished_by_self(message, client.user.id) or is_ranked
                    is_avoided = c_name in client.avoid_list
                    already_in_progress = claim_held_elsewhere(message.id)
                    if process and client.snipe_mode and is_on_wishlist and not is_avoided and has_claim_option(message, embed, client.claim_emojis) and not already_in_progress:
                        if is_key_mode_kakera_only() or not is_character_snipe_allowed(is_external_snipe=True): pass
                        else:
                            if not await snipe_delay_wait(client.snipe_delay): return
                            if await claim_character(client, message.channel, message, is_snipe=True):
                                client.snipe_happened = True; process = False

                    if process and client.kakera_snipe_mode_active:
                        desc = embed.description or ""
                        k_val = 0
                        m_k = re.search(REGEX_PATTERNS["KAKERA_VALUE"], desc)
                        if m_k: k_val = int(re.sub(r"[^\d]", "", m_k.group(1)))
                        is_avoided = c_name in client.avoid_list
                        already_in_progress = claim_held_elsewhere(message.id)
                        if k_val >= client.kakera_snipe_threshold and not is_avoided and has_claim_option(message, embed, client.claim_emojis) and not already_in_progress:
                            if is_key_mode_kakera_only() or not is_character_snipe_allowed(is_external_snipe=True): pass
                            else:
                                if not await snipe_delay_wait(client.snipe_delay): return
                                if await claim_character(client, message.channel, message, is_snipe=True, kakera_value=k_val):
                                    client.snipe_happened = True; process = False
            finally:
                if kakera_task is not None:
                    await kakera_task

    async def send_loot_command(channel, content):
        if is_inactive_hour():
            return False
        return await guarded_send(channel, content)

    client.loot_automation = (
        LootAutomation(
            client, preset_data, send=send_loot_command, wait=active_delay,
            log=lambda message, level: BotLogger.log(message, preset_name, level),
        )
        if preset_data.get("loot_mode", "off") != "off" else None
    )

    # Sphere mini-game orchestration owns no state of its own; it reuses the
    # client and the shared board lock, and every dependency it needs is a
    # nested definition above.
    client.sphere_runtime = SphereRuntime(
        client,
        target_bot_id=TARGET_BOT_ID,
        log=lambda message, log_type: BotLogger.log(message, preset_name, log_type),
        send=guarded_send,
        click=guarded_click,
        wait=active_delay,
        maintenance_active=is_maintenance_active,
        claim_pending=claim_critical_work_pending,
        resolve_channel=_resolve_administrative_command_channel,
        wake_status=wake_status_loop,
        ambiguous_error=is_ambiguous_component_interaction_error,
    )

    # Keep the production orchestration callable for focused runtime testing
    # and diagnostics without duplicating these nested state transitions.
    client._runtime_defer_owned_normal_roll_window = defer_owned_normal_roll_window
    client._runtime_schedule_owned_normal_roll_action = schedule_owned_normal_roll_action
    client._runtime_advance_predicted_reset_cycles = advance_predicted_reset_cycles
    client._runtime_complete_owned_normal_roll_transaction = complete_owned_normal_roll_transaction
    client._runtime_request_private_roll_count_sync_now = request_private_roll_count_sync_now
    client._runtime_start_roll_commands = start_roll_commands
    client._runtime_schedule_daily_rolls_claim_wake = schedule_daily_rolls_claim_wake
    client._runtime_check_status = check_status
    client._runtime_get_current_dk_power = get_current_dk_power
    client._runtime_is_tu_still_required = is_tu_still_required
    client._runtime_send_claim_click = send_claim_click
    client._runtime_verify_snipe_outcome = verify_snipe_outcome
    client._runtime_claim_character = claim_character
    client._runtime_claim_best_roll = claim_best_roll
    client._runtime_note_best_roll = note_best_roll
    client._runtime_record_claim_text_evidence = record_claim_text_evidence
    client._runtime_prepare_pending_claim = prepare_pending_claim
    client._runtime_remember_claim_fallbacks = remember_claim_fallbacks
    client._runtime_schedule_claim_fallback = schedule_claim_fallback

    # Stop may be requested while this client is being configured but before
    # discord.py owns a running loop. Check again immediately before the
    # blocking run call; shutdown_mobile_runtime also waits for this hand-off.
    with _active_clients_lock:
        should_abort_start = _mobile_runtime_stop_event.is_set()
    if should_abort_start:
        with _active_clients_lock:
            if client in _active_clients:
                _active_clients.remove(client)
        _profile_accounts.unregister(client._account_link)
        _side_roll_coordinator.unregister(client._account_link)
        return

    if IS_TERMUX:
        threading.Thread(
            target=_close_client_on_mobile_stop,
            args=(client,),
            name=f"MudaRemote-StopWatcher-{preset_name}",
            daemon=True,
        ).start()

    try:
        execution_hook = preset_data.get("_runtime_execution_hook")
        if callable(execution_hook):
            execution_completed = execution_hook(client, token)
            if preset_data.get("_runtime_mode") and execution_completed:
                raise RuntimeError("Discord client exited unexpectedly")
        else:
            client.run(token, reconnect=True, log_handler=None)
    except Exception as e:
        if isinstance(e, getattr(discord, "LoginFailure", ())):
            raise
        if _mobile_runtime_stop_event.is_set():
            return
        if preset_data.get("_runtime_mode"):
            raise
        if "set_wakeup_fd" not in str(e):
            BotLogger.log(f"Crash: {e}\n{traceback.format_exc()}", preset_name, "ERROR")
    finally:
        _profile_accounts.unregister(client._account_link)
        _side_roll_coordinator.unregister(client._account_link)
        with _active_clients_lock:
            if client in _active_clients: _active_clients.remove(client)
            _mobile_client_close_futures.pop(id(client), None)

def bot_lifecycle_wrapper(preset_name, preset_data):
    normalized = {
        "prefix": "/////////////", "mudae_prefix": "$", "roll_command": "wa",
        "min_kakera": 100, "delay_seconds": 0, "claim_interval": 180,
        "roll_interval": 60, "max_dk_power": 100,
    }
    normalized.update(preset_data)
    preset_data = normalized
    validation_errors = validate_preset(preset_data, resolved_token=preset_data.get("token"))
    if validation_errors:
        print_log("Preset validation failed: " + " | ".join(validation_errors), preset_name, "ERROR")
        return
    while not _mobile_runtime_stop_event.is_set() and not _mobile_preset_stopped(preset_name, preset_data):
        try:
            run_bot(preset_name, preset_data)
        except Exception as e:
            if isinstance(e, getattr(discord, "LoginFailure", ())):
                print_log(
                    "Discord rejected this token (401 Unauthorized). Re-enter the current token in the preset, save it, then restart. Automatic restart has been stopped.",
                    preset_name,
                    "ERROR",
                )
                return
            print_log(f"Instance crashed: {e}\n{traceback.format_exc()}", preset_name, "ERROR")
        # A normal client.close() used to fall through to an unconditional
        # sleep/reconnect, resurrecting profiles after Android Stop. The event
        # makes both the retry delay and the next launch cancellable.
        if _mobile_wait_or_preset_stopped(preset_name, preset_data, 60):
            return


def _mobile_source_name(preset_name, preset_data):
    return str((preset_data or {}).get("_source_preset_name") or preset_name)


def _mobile_account_index(preset_data):
    try:
        return max(1, int((preset_data or {}).get("_account_index", 1) or 1))
    except (TypeError, ValueError):
        return 1


def _mobile_client_account_index(client):
    return getattr(getattr(client, "_account_link", None), "account_index", 1)


def _mobile_preset_stopped(preset_name, preset_data):
    source = _mobile_source_name(preset_name, preset_data)
    with _active_clients_lock:
        return (source in _mobile_stopped_presets
                or (source, _mobile_account_index(preset_data)) in _mobile_stopped_accounts)


def _mobile_wait_or_preset_stopped(preset_name, preset_data, seconds):
    """Wait up to ``seconds``; True as soon as everything or this profile is stopped."""
    deadline = time.monotonic() + max(0.0, float(seconds))
    while True:
        if _mobile_preset_stopped(preset_name, preset_data):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if _mobile_runtime_stop_event.wait(min(0.5, remaining)):
            return True


def _close_mobile_clients(owned, deadline):
    """Ask every client ``owned()`` returns to close, until none is left or ``deadline`` passes."""
    close_futures = []
    while time.monotonic() < deadline:
        pending = owned()
        if not pending:
            break
        for client in pending:
            try:
                if client.is_closed():
                    continue
            except Exception:
                pass
            future = _request_mobile_client_close(client)
            if future is not None and future not in close_futures:
                close_futures.append(future)
        time.sleep(0.05)
    return len(owned())


def stop_mobile_presets(preset_names, timeout_seconds=8.0):
    """Close the accounts of the named profiles only (per-profile Stop on Android).

    The profiles' lifecycle loops see the stop and do not reconnect; every
    other profile keeps running. Returns how many of their clients are still
    registered when the bounded wait ends (0 = all closed).
    """
    names = {str(name) for name in (preset_names or ()) if str(name)}
    if not names:
        return 0
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    with _active_clients_lock:
        _mobile_stopped_presets.update(names)

    def owned():
        with _active_clients_lock:
            return [client for client in _active_clients
                    if getattr(getattr(client, "_preset_reload", None), "name", None) in names]

    return _close_mobile_clients(owned, deadline)


def stop_mobile_accounts(preset_name, account_indexes, timeout_seconds=8.0):
    """Close single accounts of one profile (per-account Stop on Home).

    ``account_indexes``: 1 = the profile's main, 2.. = its alts. Their lifecycle
    loops see the stop and do not reconnect; the profile's other accounts and
    every other profile keep running. Returns how many of these clients are
    still registered when the bounded wait ends (0 = all closed).
    """
    name = str(preset_name or "")
    indexes = set()
    for value in account_indexes or ():
        try:
            if int(value) >= 1:
                indexes.add(int(value))
        except (TypeError, ValueError):
            continue
    if not name or not indexes:
        return 0
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    with _active_clients_lock:
        _mobile_stopped_accounts.update((name, index) for index in indexes)

    def owned():
        with _active_clients_lock:
            return [client for client in _active_clients
                    if getattr(getattr(client, "_preset_reload", None), "name", None) == name
                    and _mobile_client_account_index(client) in indexes]

    return _close_mobile_clients(owned, deadline)


def start_preset_thread(preset_name, preset_data):
    if not preset_data.get("token"):
        print_log("Preset has no token. Save it in the editor or set the preset token environment variable.", preset_name, "ERROR")
        return None
    with _active_clients_lock:
        # Starting an account again lifts its own earlier Stop. A profile-wide Stop becomes a
        # Stop of its OTHER accounts, so their loops still do not reconnect on their own.
        source = _mobile_source_name(preset_name, preset_data)
        index = _mobile_account_index(preset_data)
        if source in _mobile_stopped_presets:
            _mobile_stopped_presets.discard(source)
            try:
                count = max(1, int(preset_data.get("_account_count", 1) or 1))
            except (TypeError, ValueError):
                count = 1
            _mobile_stopped_accounts.update((source, other) for other in range(1, count + 1) if other != index)
        _mobile_stopped_accounts.discard((source, index))
    t = threading.Thread(target=bot_lifecycle_wrapper, args=(preset_name, preset_data), daemon=True)
    t.start()
    return t


def start_active_preset_threads(preset_names, start_index=0):
    """Start only selected runnable presets with compact active-order stagger offsets."""
    started = []
    for preset_name, preset_data in prepare_active_presets(
        preset_names,
        presets,
        start_index=start_index,
    ):
        thread = start_preset_thread(preset_name, preset_data)
        if thread:
            started.append(thread)
    return started

class StdinEnterMapper:
    def __init__(self, original_stdin):
        self.original_stdin = original_stdin
    def read(self, n=1):
        char = self.original_stdin.read(n)
        return '\r' if char == '\n' else char
    def readline(self, *args, **kwargs):
        return self.original_stdin.readline(*args, **kwargs).replace('\n', '\r')
    def __getattr__(self, name):
        return getattr(self.original_stdin, name)

def main_menu():
    import inquirer
    banner = r"""
  __  __ _    _ _____          _____  ______ __  __  ____ _______ ______
 |  \/  | |  | |  __ \   /\   |  __ \|  ____|  \/  |/ __ \__   __|  ____|
 | \  / | |  | | |  | | /  \  | |__) | |__  | \  / | |  | | | |  | |__
 | |\/| | |  | | |  | |/ /\ \ |  _  /|  __| | |\/| | |  | | | |  |  __|
 | |  | | |__| | |__| / ____ \| | \ \| |____| |  | | |__| | | |  | |____
 |_|  |_|\____/|_____/_/    \_\_|  \_\______|_|  |_|\____/  |_|  |______|
"""
    print(console_text("\033[1;36m" + banner + "\033[0m\n"))
    _menu_active.set()
    if os.name != 'nt' and not IS_TERMUX:
        import termios
        global _original_terminal_settings
        if _original_terminal_settings is not None:
            try:
                termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
                termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, _original_terminal_settings)
            except Exception: pass

    original_stdin = sys.stdin
    if os.name != 'nt' and not IS_TERMUX: sys.stdin = StdinEnterMapper(sys.stdin)

    def safe_prompt(q):
        ans = inquirer.prompt(q)
        if os.name != 'nt' and not IS_TERMUX:
            try:
                import termios
                termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
            except Exception: pass
        return ans

    threads = []
    try:
        while True:
            opts = ['Select and Run Preset', 'Select and Run Multiple', 'Exit']
            q = [inquirer.List('opt', message="Select Option", choices=opts)]
            ans = safe_prompt(q)
            if not ans or ans['opt'] == 'Exit': break

            if ans['opt'] == 'Select and Run Preset':
                p_ans = safe_prompt([inquirer.List('p', message="Preset", choices=list(presets.keys()))])
                if p_ans:
                    threads = [thread for thread in threads if thread and thread.is_alive()]
                    threads.extend(start_active_preset_threads([p_ans['p']], start_index=len(threads)))
            elif ans['opt'] == 'Select and Run Multiple':
                p_ans = safe_prompt([inquirer.Checkbox('p', message="Presets", choices=list(presets.keys()))])
                if p_ans:
                    threads = [thread for thread in threads if thread and thread.is_alive()]
                    threads.extend(start_active_preset_threads(p_ans['p'], start_index=len(threads)))
    finally:
        sys.stdin = original_stdin
        _menu_active.clear()
    if threads:
        print(console_text(f"\033[1;32m[{BOT_NAME}] Press 'p' at any time to pause/resume all bots, 't' to check $tu now.\033[0m"))

def shutdown_mobile_runtime(timeout_seconds=8.0):
    """Cancel retries and close every mobile client with bounded waiting.

    Stop can arrive before a freshly-created client's event loop starts. Keep
    polling those registered clients for a short bounded window so that race
    cannot escape the shutdown snapshot and connect after the service stops.
    """
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    with _active_clients_lock:
        _mobile_runtime_stop_event.set()
        clients = list(_active_clients)

    pending = list(clients)
    close_futures = []
    while pending and time.monotonic() < deadline:
        still_pending = []
        for client in pending:
            try:
                if client.is_closed():
                    continue
            except Exception:
                pass
            future = _request_mobile_client_close(client)
            if future is not None:
                if future not in close_futures:
                    close_futures.append(future)
            else:
                still_pending.append(client)
        pending = still_pending
        if pending:
            time.sleep(0.05)

    for future in close_futures:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            future.result(timeout=remaining)
        except Exception:
            pass

    # A completed Client.close() future normally releases client.run() a few
    # scheduler ticks later. Give that graceful path the rest of the caller's
    # existing deadline before considering an event-loop stop.
    while time.monotonic() < deadline:
        with _active_clients_lock:
            if not any(client in _active_clients for client in clients):
                break
        time.sleep(0.05)

    # A gateway or component interaction can occasionally leave Client.close()
    # waiting beyond its bounded window. Android cannot safely kill a Python
    # thread, so stop the owned event loop as the final in-process fallback.
    # bot_lifecycle_wrapper sees the mobile stop event and will not reconnect.
    with _active_clients_lock:
        still_active = [client for client in clients if client in _active_clients]
    forced_loops = 0
    for client in still_active:
        loop = getattr(client, "_mobile_owned_loop", None) or getattr(client, "loop", None)
        try:
            if loop and loop.is_running():
                def cancel_and_stop(owned_loop=loop):
                    for task in asyncio.all_tasks(owned_loop):
                        task.cancel()
                    owned_loop.stop()
                loop.call_soon_threadsafe(cancel_and_stop)
                forced_loops += 1
        except (AttributeError, RuntimeError):
            pass
    if forced_loops:
        print_system_log(
            f"Mobile stop forced {forced_loops} unresponsive Discord loop(s) to exit.",
            "WARN",
        )

    return len(clients)

def reset_mobile_runtime():
    """Reset process-wide mobile state after the previous workers have exited."""
    global _global_paused, _claim_coordinator, _server_reset_coordinator, _tu_interval_coordinator
    global _alt_roll_board, _profile_accounts, _side_roll_coordinator, _kakera_share_board
    with _active_clients_lock:
        _active_clients.clear()
        _mobile_client_close_futures.clear()
        _mobile_runtime_stop_event.clear()
        _mobile_stopped_presets.clear()
        _mobile_stopped_accounts.clear()
    _global_paused = False
    _claim_coordinator = ClaimCoordinator()
    _server_reset_coordinator = ServerResetCoordinator()
    _tu_interval_coordinator = GlobalIntervalCoordinator()
    _alt_roll_board = _alt_claim.AltRollBoard()
    _profile_accounts = _alt_claim.ProfileAccounts()
    _kakera_share_board = _alt_claim.AltRollBoard()
    _side_roll_coordinator = SideRollCoordinator()
    with _profile_card_lines_lock:
        _profile_card_lines.clear()
    BotLogger.reset_secrets()

def parse_args(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Mudae Bot Helper")
    parser.add_argument("--preset", type=str, help="Name of the preset to run")
    parser.add_argument("--all", action="store_true", help="Run all presets")
    parser.add_argument("--stagger-index", type=int, default=0, help="Active preset position for automated staggering")
    return parser.parse_args(argv)

def run_cli(argv=None):
    load_desktop_presets()
    console_supports_colors()
    cleanup_after_update()
    if load_startup_update_check_setting():
        update_result = check_for_updates()
    else:
        update_result = None
        print_system_log("Update check at startup is off.", "INFO")
    if update_result == "frozen":
        print_system_log("Exiting so the updater helper can replace MudaRemote and relaunch it.", "RESET")
        sys.exit(0)
    if update_result == "source" and not (
        os.environ.get("TERMUX_VERSION") == "MudaRemote-Android"
        or os.environ.get("MUDAREMOTE_RUNTIME_HOME")
    ):
        print_system_log("Relaunching with the updated files...", "RESET")
        if os.name == "nt":
            subprocess.Popen([sys.executable] + sys.argv, cwd=get_base_path(), creationflags=subprocess.CREATE_NEW_CONSOLE)
            sys.exit(0)
        os.execv(sys.executable, [sys.executable] + sys.argv)
    if update_result == "git":
        print_system_log("Running from a Git checkout: update manually with 'git pull'; files were not changed.", "INFO")
    args = parse_args(argv)
    if args.preset:
        if args.preset in presets:
            prepared = prepare_active_presets([args.preset], presets, start_index=args.stagger_index)
            if prepared:
                if len(prepared) == 1:
                    bot_lifecycle_wrapper(*prepared[0])
                else:
                    launched = [
                        start_preset_thread(preset_name, preset_data)
                        for preset_name, preset_data in prepared
                    ]
                    for thread in launched:
                        if thread:
                            thread.join()
            else:
                print(f"Preset '{args.preset}' has no token.")
        else:
            print(f"Preset '{args.preset}' not found.")
    elif args.all:
        started = start_active_preset_threads(list(presets.keys()), start_index=args.stagger_index)
        for t in started:
            if t: t.join()
    else:
        main_menu()
        try:
            while True: time.sleep(1)
        except KeyboardInterrupt:
            print("\n[MudaRemote] Shutting down...")

if __name__ == "__main__":
    run_cli()
