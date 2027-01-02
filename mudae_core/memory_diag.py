"""Memory housekeeping for long-running Discord clients.

discord.py-self stores every successful interaction in its interaction table
without the 15-entry limit its own helper applies, so a bot that rolls through
slash commands or clicks buttons keeps one object per action for as long as
the process lives. ``install_interaction_limit`` routes those stores through
the bounded helper.

By default it also keeps every member it hears about in every server until
that member leaves the server. ``small_member_cache`` turns that off.

``memory_report`` builds a one-line summary of the process size and the
largest caches so a growing cloud process can be explained from its log.
"""

import collections
import gc
import os

INTERACTION_LIMIT = 15


def install_interaction_limit(state_cls):
    """Keep the interaction table of ``state_cls`` bounded. Safe to call twice."""
    original = getattr(state_cls, "parse_interaction_create", None)
    if original is None or getattr(original, "_mudaremote_bounded", False):
        return False

    def parse_interaction_create(self, data):
        original(self, data)
        interactions = getattr(self, "_interactions", None)
        if interactions is None:
            return
        while len(interactions) > INTERACTION_LIMIT:
            try:
                interactions.popitem(last=False)
            except TypeError:
                interactions.pop(next(iter(interactions)))

    parse_interaction_create._mudaremote_bounded = True
    state_cls.parse_interaction_create = parse_interaction_create
    return True


def small_member_cache(flags_cls):
    """Cache flags that keep our own member and people who are in voice now.

    The library always keeps our own member. Voice stays on because with no
    flag at all it also stops sharing user objects between messages.
    """
    flags = flags_cls.all()
    flags.other = False
    return flags


def process_rss_mb():
    """Resident memory of this process in MB, or None when it cannot be read."""
    try:
        with open("/proc/self/status", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def _size(value):
    try:
        return len(value)
    except TypeError:
        return 0


def cache_sizes(client):
    """Sizes of the client caches that grow with traffic."""
    state = getattr(client, "_connection", None)
    guilds = list(getattr(state, "_guilds", {}).values()) if state is not None else []
    sizes = {
        "guilds": len(guilds),
        "members": sum(_size(getattr(g, "_members", ())) for g in guilds),
        "guild_presences": sum(_size(p) for p in getattr(state, "_guild_presences", {}).values()),
        "channels": sum(_size(getattr(g, "_channels", ())) for g in guilds),
    }
    if state is not None:
        for name in ("_messages", "_users", "_presences", "_interactions", "_interaction_cache",
                     "_call_message_cache", "_emojis", "_private_channels"):
            sizes[name.lstrip("_")] = _size(getattr(state, name, ()))
    for name in ("sniped_messages", "series_sniped_messages", "kakera_value_sniped_messages",
                 "kakera_reaction_sniped_messages", "processed_claim_messages",
                 "_rt_failed_message_ids", "claim_retry_counts", "_classified_mk_roll_messages",
                 "collected_rolls", "collected_kakera_rolls"):
        sizes[name.lstrip("_")] = _size(getattr(client, name, ()))
    return sizes


_malloc_trim = None


def release_free_memory():
    """Hand freed heap pages back to the OS. True when glibc did it.

    glibc keeps memory Python has freed inside its arenas, so a long-running
    process stays at its peak size. ``malloc_trim(0)`` returns those pages.
    Elsewhere, such as Windows, macOS or Android, this does nothing.
    """
    global _malloc_trim
    if _malloc_trim is None:
        _malloc_trim = False
        try:
            import ctypes
            _malloc_trim = ctypes.CDLL("libc.so.6").malloc_trim
            _malloc_trim.argtypes = [ctypes.c_size_t]
            _malloc_trim.restype = ctypes.c_int
        except (OSError, AttributeError, ImportError):
            _malloc_trim = False
    if not _malloc_trim:
        return False
    try:
        return bool(_malloc_trim(0))
    except Exception:
        return False


def top_object_types(limit=12):
    """The most common live object types, as (name, count) pairs."""
    counts = collections.Counter(type(obj).__name__ for obj in gc.get_objects())
    return counts.most_common(limit)


def memory_report(client, include_types=True):
    """One log line: process size, cache sizes and, optionally, top object types."""
    rss = process_rss_mb()
    parts = ["Memory: rss={}".format("{}MB".format(rss) if rss is not None else "n/a")]
    parts.append("pid={}".format(os.getpid()))
    parts.extend("{}={}".format(k, v) for k, v in cache_sizes(client).items() if v)
    if include_types:
        parts.append("top=" + ",".join("{}:{}".format(n, c) for n, c in top_object_types()))
    return " ".join(parts)
