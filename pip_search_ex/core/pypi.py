import time
import json
import requests
import importlib.metadata
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from packaging.utils import canonicalize_name
import subprocess
import sys
import os
import tempfile

try:
    from packaging.version import Version, InvalidVersion
except ImportError:
    Version = None
    InvalidVersion = Exception


# ---------------------------------------------------------------------------
# CONSTANTS
# ---------------------------------------------------------------------------

INDEX_URL = "https://pypi.org/simple/"
HEADERS = {"Accept": "application/vnd.pypi.simple.v1+json"}
META_URL = "https://pypi.org/pypi/{name}/json"

CACHE_DIR = Path.home() / ".cache" / "pip_search_ex"
INDEX_CACHE_FILE = CACHE_DIR / "simple_index.json"
METADATA_DB_FILE = CACHE_DIR / "metadata_db.json"
METADATA_DB_LOCK = CACHE_DIR / "metadata_db.lock"
VERSION_CACHE_FILE = CACHE_DIR / "version_cache.json"

# Global state for cache worker logging preference (set once at startup)
_ENABLE_CACHE_LOGGING = False

# Every cache file is written through write_json_atomic: a temp file in the cache folder, then a rename.
TEMP_PREFIX = ".tmp_"
# Older versions used these temp names; leftovers are still cleaned up.
LEGACY_TEMP_PATTERNS = (".metadata_tmp_*.json", ".version_tmp_*.json")
STALE_TEMP_SECONDS = 3600


def write_json_atomic(path, obj, private=True):
    """Write obj as JSON to path so a reader never sees half a file and an interrupted write
    leaves the old file in place. Raises on failure; callers decide whether that matters.

    private=True gives the file 0600 (as the metadata and version caches always had);
    private=False gives it the normal permissions for a new file (umask applies).
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=path.parent, prefix=f"{TEMP_PREFIX}{path.name}.", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f)
            f.flush()
            os.fsync(f.fileno())
        if not private:
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(temp_path, 0o666 & ~umask)
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def remove_stale_temp_files(folder=None, max_age=STALE_TEMP_SECONDS):
    """Delete temp files left by a write that was killed. Only files older than max_age seconds:
    a younger one may belong to another PSE process that is writing right now."""
    import glob
    folder = Path(folder) if folder else CACHE_DIR
    now = time.time()
    for pattern in (f"{TEMP_PREFIX}*",) + LEGACY_TEMP_PATTERNS:
        for temp_file in glob.glob(str(folder / pattern)):
            try:
                if now - os.path.getmtime(temp_file) > max_age:
                    os.unlink(temp_file)
            except OSError:
                pass

def _migrate_cache_structure():
    """One-time migration: Split versions from metadata_db into version_cache.
    
    OLD: metadata_db.json = {packages: {name, version, summary}}
    NEW: metadata_db.json = {packages: {name, summary}}
         version_cache.json = {versions: {canonical_name: version}} (built fresh)
    
    This allows version refresh without re-downloading summaries.
    Only runs if version_cache doesn't exist but metadata_db does.
    
    NOTE: Old versions are STALE, so we DON'T migrate them.
    They'll be fetched fresh on-demand during searches.
    """
    # Skip if already migrated
    if VERSION_CACHE_FILE.exists():
        return
    
    # Skip if no metadata to migrate
    if not METADATA_DB_FILE.exists():
        return
    
    try:
        # Load old structure
        with METADATA_DB_FILE.open("r", encoding="utf-8") as f:
            data = json.load(f)
        
        packages = data.get("packages", {})
        if not packages:
            return  # Nothing to migrate
        
        # Remove versions from metadata (keep only name + summary)
        new_packages = {}
        for canonical_name, pkg_data in packages.items():
            new_packages[canonical_name] = {
                "name": pkg_data.get("name", canonical_name),
                "summary": pkg_data.get("summary", ""),
            }
        
        # Update metadata_db (summaries only)
        data["packages"] = new_packages
        write_json_atomic(METADATA_DB_FILE, data)
        
        # DON'T create version_cache - let it be built fresh
        # Versions will be fetched on-demand during searches
        
    except Exception:
        # Migration failed - not critical, will work with old structure
        pass


def set_cache_logging(enable):
    """Set cache worker logging preference (called once at startup).
    
    This is set by the CLI based on --status flag and used by all
    subsequent cache worker operations. Displays don't need to know about it.
    
    Also cleans up any orphaned temp files from interrupted writes.
    Also performs one-time migration from old cache structure to new.
    """
    global _ENABLE_CACHE_LOGGING
    _ENABLE_CACHE_LOGGING = enable
    
    # Clean up orphaned temp files (from crashed/killed processes)
    remove_stale_temp_files()
    
    # Auto-cleanup: Delete stale version_cache from v2.0.2 bad migration
    # The bad migration copied stale versions, so check if metadata_db still has versions
    # If metadata_db has versions, then version_cache is stale (old structure not fully migrated)
    try:
        if VERSION_CACHE_FILE.exists() and METADATA_DB_FILE.exists():
            # Quick check: Does metadata_db still have version keys?
            with METADATA_DB_FILE.open("r", encoding="utf-8") as f:
                data = json.load(f)
                packages = data.get("packages", {})
                
                # Check first package for version key (old format)
                if packages:
                    first_pkg = next(iter(packages.values()))
                    if "version" in first_pkg:
                        # Old format still present! version_cache is stale
                        # Delete it and let migration run properly
                        VERSION_CACHE_FILE.unlink()
    except Exception:
        pass
    
    # One-time migration: Extract versions from metadata_db to version_cache
    _migrate_cache_structure()

CACHE_TTL = 24 * 60 * 60              # 24h -- index ETag refresh
MISSING_NAME_RECHECK = 60 * 60        # 1h -- recheck a stale index when a typed exact name is not in it
RETRY_UNKNOWN_AFTER = 24 * 60 * 60    # 24h -- a lookup that found nothing is tried again after this
VERSION_UNKNOWN = "unknown"           # PyPI answered, but has no such package page
VERSION_OFFLINE = "offline"           # PyPI could not be asked (network down, timeout, server error)
META_ENTRY_TTL = 360 * 24 * 60 * 60  # 360 days -- per-entry LRU TTL
MAX_RESULTS = 200


def _meta_entry_get(db, canon):
    """Read a metadata entry from db, updating its accessed timestamp.

    Returns the entry dict if present and not stale, None if absent or stale.
    Stale = not accessed in META_ENTRY_TTL seconds.
    """
    entry = db.get(canon)
    if entry is None:
        return None
    now = time.time()
    accessed = entry.get("accessed", entry.get("fetched", 0))
    if now - accessed > META_ENTRY_TTL:
        # Stale -- evict and treat as cache miss
        del db[canon]
        return None
    # Hit -- reset the access clock
    entry["accessed"] = now
    return entry


def _meta_entry_set(db, canon, name, version, summary):
    """Write a metadata entry to db with current fetched and accessed timestamps."""
    now = time.time()
    db[canon] = {
        "name": name,
        "version": version,
        "summary": summary,
        "fetched": now,
        "accessed": now,
    }


# ---------------------------------------------------------------------------
# SELF-UPDATE CHECK
# ---------------------------------------------------------------------------

def _notify(text, end="\n"):
    """Say something to the person on stderr, so stdout stays clean for tables, CSV and pipes."""
    print(text, end=end, file=sys.stderr, flush=True)


def check_self_update():
    """Check if pip-search-ex itself is outdated.

    Only checks once per 24 hours to avoid hitting PyPI on every run.
    Shows notification but doesn't prompt if:
    - Installed as root but running as user
    - No response after 5 seconds
    """
    try:
        installed_version = importlib.metadata.version("pip-search-ex")
    except importlib.metadata.PackageNotFoundError:
        return False

    # TTL check -- only hit PyPI once per 24h
    UPDATE_CHECK_FILE = CACHE_DIR / "last_update_check.json"
    UPDATE_CHECK_TTL = 24 * 60 * 60  # 24 hours
    try:
        if UPDATE_CHECK_FILE.exists():
            data = json.loads(UPDATE_CHECK_FILE.read_text())
            if time.time() - data.get("checked_at", 0) < UPDATE_CHECK_TTL:
                # Asked PyPI less than 24 hours ago: no network call, and no repeat of the notice
                return False
    except Exception:
        pass  # unreadable check file: just ask again

    try:
        resp = requests.get(META_URL.format(name="pip-search-ex"), timeout=5)
        resp.raise_for_status()
        latest_version = resp.json().get("info", {}).get("version")
        # Cache the result
        try:
            write_json_atomic(UPDATE_CHECK_FILE, {
                "checked_at": time.time(),
                "latest_version": latest_version,
            }, private=False)
        except Exception:
            pass
    except Exception:
        return False
    
    if not latest_version or latest_version == installed_version:
        return False
    
    if Version:
        try:
            if Version(latest_version) <= Version(installed_version):
                return False
        except InvalidVersion:
            return False
    
    # Check if installed as root but running as user
    install_path = None
    try:
        dist = importlib.metadata.distribution("pip-search-ex")
        install_path = Path(dist._path).parent
    except Exception:
        pass
    
    needs_root = False
    if install_path and not os.access(install_path, os.W_OK):
        needs_root = True
    
    _notify(f"\n⚠️  pip-search-ex {latest_version} is available (you have {installed_version})")

    if needs_root:
        _notify("Run with sudo/root to update: sudo pip install --upgrade pip-search-ex\n")
        return False

    # Only ask when a person is there to answer: stdin and stdout both terminals.
    # Piped or redirected runs get the one-line notice on stderr and nothing else.
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False

    # Prompt with 5-second timeout
    _notify("Update now? [Y/n] (auto-decline in 5s): ", end="")

    import select
    ready, _, _ = select.select([sys.stdin], [], [], 5.0)
    if not ready:
        _notify("\n(timed out)")
        return False
    response = sys.stdin.readline().strip().lower()

    if response in ('', 'y', 'yes'):
        _notify("Updating pip-search-ex...")
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--upgrade", "pip-search-ex"],
            capture_output=True,
            text=True
        )
        if result.returncode == 0:
            _notify("✓ Updated! Restarting with your search...\n")
            # Re-execute with same arguments
            os.execv(sys.executable, [sys.executable] + sys.argv)
        else:
            _notify(f"✗ Update failed: {result.stderr}\n")

    _notify("")
    return False


def package_needs_root(package_name):
    """Check if a package requires root/sudo privileges to modify.
    
    Returns:
        (bool, str): (needs_root, install_location)
        - needs_root: True if package is installed system-wide and user can't modify
        - install_location: "system" or "user" or "unknown"
    """
    try:
        dist = importlib.metadata.distribution(package_name)
        install_path = Path(dist._path).parent
        
        # Check if we have write access to the install location
        if not os.access(install_path, os.W_OK):
            # Determine if system or user install
            install_str = str(install_path).lower()
            if any(x in install_str for x in ['/usr/', '/lib/python', 'site-packages']):
                if '/local/' not in install_str and '/.local/' not in install_str:
                    return True, "system"
            return True, "system"  # Can't write but installed somewhere
        else:
            # We have write access - user install or we're root
            if '/.local/' in str(install_path).lower():
                return False, "user"
            else:
                return False, "system"  # Running as root
    except Exception:
        return False, "unknown"


# ---------------------------------------------------------------------------
# INDEX FETCHING
# ---------------------------------------------------------------------------

def fetch_index(force_refresh=False, max_age=CACHE_TTL, timeout=20):
    """Fetch PyPI simple index (list of package names only).

    max_age: the cached copy is used without any network call while it is younger than this."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache = {}
    headers = dict(HEADERS)

    if INDEX_CACHE_FILE.exists() and not force_refresh:
        try:
            with INDEX_CACHE_FILE.open("r", encoding="utf-8") as f:
                cache = json.load(f)

            fetched_at = cache.get("fetched_at", 0)
            if (time.time() - fetched_at) < max_age and cache.get("data"):
                return cache["data"].get("projects", [])

            if cache.get("etag"):
                headers["If-None-Match"] = cache["etag"]
            if cache.get("last_modified"):
                headers["If-Modified-Since"] = cache["last_modified"]
        except Exception:
            cache = {}

    try:
        r = requests.get(INDEX_URL, headers=headers, timeout=timeout)
        if r.status_code == 304 and cache:
            # Data unchanged -- warm-restart the TTL so we don't hit the
            # network again until CACHE_TTL seconds from now
            try:
                cache["fetched_at"] = time.time()
                write_json_atomic(INDEX_CACHE_FILE, cache, private=False)
            except Exception:
                pass
            return cache["data"].get("projects", [])

        r.raise_for_status()
        data = r.json()

        try:
            write_json_atomic(INDEX_CACHE_FILE, {
                "fetched_at": time.time(),
                "etag": r.headers.get("ETag"),
                "last_modified": r.headers.get("Last-Modified"),
                "data": data,
            }, private=False)
        except Exception:
            pass

        return data.get("projects", [])
    except requests.RequestException:
        # Offline: an old copy beats nothing. With no copy at all the caller gets [] and says so.
        return cache.get("data", {}).get("projects", []) if cache else []


# ---------------------------------------------------------------------------
# BACKGROUND CACHE WORKER MANAGEMENT
# ---------------------------------------------------------------------------

def _current_user():
    """The current user as pgrep -u wants it. The uid always exists; $USER often does not
    (cron, containers, su, services), and a wrong name made pgrep match nothing."""
    return str(os.getuid()) if hasattr(os, "getuid") else os.getenv("USER", "unknown")


def stop_cache_worker():
    """Kill any existing cache worker processes for this user.
    
    Also deletes the worker log file as part of graceful cleanup.
    """
    import subprocess
    
    try:
        # Find all cache worker processes for this user
        result = subprocess.run(
            # Exactly how start_cache_worker launches it. '.' escaped: unescaped it matched any
            # character, so e.g. an editor open on pip_search_ex/cache_worker.py was killed too.
            ['pgrep', '-u', _current_user(), '-f', '--', r'-m pip_search_ex\.cache_worker'],
            capture_output=True,
            text=True
        )
        
        if result.returncode == 0:
            pids = result.stdout.strip().split('\n')
            for pid in pids:
                if pid and pid.strip():
                    try:
                        subprocess.run(['kill', '-9', pid.strip()], stderr=subprocess.DEVNULL)
                    except Exception:
                        pass
    except Exception:
        pass
    
    # Clean up log file after stopping worker
    log_file = CACHE_DIR / "worker.log"
    if log_file.exists():
        try:
            log_file.unlink()
        except Exception:
            pass


def start_cache_worker(searched_packages=None):
    """Start background cache worker process.
    
    Args:
        searched_packages: List of package names that were just searched for (optional)
    
    Logging is controlled by global _ENABLE_CACHE_LOGGING state (set at startup).
    """
    import subprocess
    import json
    
    if searched_packages is None:
        searched_packages = []
    
    # Limit to 200 packages to avoid environment variable size limits
    if len(searched_packages) > 200:
        searched_packages = searched_packages[:200]
    
    try:
        # Kill any existing workers first (this also deletes the log file)
        stop_cache_worker()
        
        # Prepare environment with searched packages
        env = os.environ.copy()
        if searched_packages:
            env['PIP_SEARCH_EX_PACKAGES'] = json.dumps(searched_packages)
        
        # Pass logging preference to worker (from global state)
        if _ENABLE_CACHE_LOGGING:
            env['PIP_SEARCH_EX_ENABLE_LOGGING'] = '1'
        
        # Spawn worker as fully detached process
        subprocess.Popen(
            [sys.executable, '-m', 'pip_search_ex.cache_worker'],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True  # Fully detach from parent
        )
    except Exception:
        # Worker failed to start - not critical, just means no background caching
        pass





def load_metadata_db_with_index():
    """Load metadata DB. Returns (packages_dict, []).

    index_snapshot is no longer stored in metadata_db.json -- use
    simple_index.json (fetch_index) for completeness calculations.
    The empty list return is kept for call-site compatibility.
    """
    if not METADATA_DB_FILE.exists():
        return {}, []

    try:
        with METADATA_DB_FILE.open("r", encoding="utf-8") as f:
            data = json.load(f)
            packages = data.get("packages", {})

            if not isinstance(packages, dict):
                raise ValueError("Corrupted cache: packages not a dict")

            return packages, []
    except Exception:
        print("Warning: Corrupted cache detected, rebuilding...")
        try:
            METADATA_DB_FILE.unlink()
        except Exception:
            pass
        return {}, []


def _save_incremental_progress(packages_dict, index_snapshot=None):
    """Save metadata DB (packages only -- no index_snapshot embedded).

    index_snapshot argument kept for call-site compatibility but is ignored.
    simple_index.json already holds the index; duplicating it here was causing
    metadata_db.json to balloon to 40MB+.
    """
    try:
        write_json_atomic(METADATA_DB_FILE, {
            "timestamp": time.time(),
            "packages": packages_dict,
        })
    except Exception:
        pass


# Alias for convenience
_save_metadata_db = _save_incremental_progress


# ---------------------------------------------------------------------------
# VERSION CACHE (separate from metadata for refresh without re-downloading)
# ---------------------------------------------------------------------------

def load_version_cache():
    """Load version cache (canonical_name -> version mapping).
    
    Returns dict: {canonical_name: version_string}
    """
    if not VERSION_CACHE_FILE.exists():
        return {}
    
    try:
        with VERSION_CACHE_FILE.open("r", encoding="utf-8") as f:
            data = json.load(f)
            return data.get("versions", {})
    except Exception:
        return {}


def save_version_cache(versions):
    """Save version cache atomically.
    
    Args:
        versions: Dict of {canonical_name: version_string}
    """
    try:
        write_json_atomic(VERSION_CACHE_FILE, {
            "timestamp": time.time(),
            "versions": versions,
        })
    except Exception:
        pass  # Don't fail if we can't save


def cache_status_label(cache_percent):
    """The --status banner text, shared by --raw and the TUI so they always say the same thing."""
    if cache_percent >= 100:
        return "✅ Extended cache complete"
    return f"📊 Local extended cache: {cache_percent}% complete"


def is_cache_complete():
    """Check if metadata cache exists and is usable.
    
    Returns: (usable, completeness_percent)
        - usable: True if cache exists and can be used
        - completeness_percent: 0-100, percentage of PyPI cached
    """
    if not METADATA_DB_FILE.exists():
        return False, 0
    
    try:
        with METADATA_DB_FILE.open("r", encoding="utf-8") as f:
            data = json.load(f)
            
            # Check if we have any packages cached
            packages = data.get("packages", {})
            cache_size = len(packages)
            
            if cache_size == 0:
                return False, 0
            
            # Calculate completeness percentage
            try:
                projects = fetch_index(force_refresh=False)
                pypi_size = len(projects) if projects else 0

                if pypi_size > 0:
                    completeness = int((cache_size / pypi_size) * 100)
                else:
                    # Estimate based on typical PyPI size (~738K)
                    completeness = int((cache_size / 738000) * 100)
            except Exception:
                # Estimate based on typical PyPI size
                completeness = int((cache_size / 738000) * 100)
            
            # Clamp to 0-100
            completeness = max(0, min(100, completeness))
            
            # Check age - cache is valid if less than 1 year old
            timestamp = data.get("timestamp", 0)
            age = time.time() - timestamp
            
            if age >= CACHE_TTL:
                return False, 0
            
            # Never use cache as "ready" - always do name-based search first
            # Metadata search is opportunistic based on what's cached
            return False, completeness
    except Exception:
        return False, 0


# ---------------------------------------------------------------------------
# INSTALLED PACKAGES
# ---------------------------------------------------------------------------

# Paths that indicate distro-managed packages (installed by apt/dnf/pacman etc)
_DISTRO_PATHS = (
    '/usr/lib/python3/dist-packages',
    '/usr/lib/python3',
    '/usr/share/pyshared',
)
# Paths that indicate root-pip-installed packages (not distro)
_ROOT_PIP_PATHS = (
    '/usr/local/lib',
    '/usr/lib/python',   # fallback for non-distro system installs
)
# INSTALLER file values that indicate distro management
_DISTRO_INSTALLERS = ('apt', 'dpkg', 'rpm', 'dnf', 'yum', 'pacman', 'zypper',
                      'pkg', 'slackpkg', 'slapt-get')

_is_root = (os.getuid() == 0) if hasattr(os, 'getuid') else False


def _classify_dist(dist):
    """Classify a distribution as 'distro', 'root', or 'user'.

    Returns one of:
        'distro'  -- installed by the system package manager
        'root'    -- installed by pip/uv as root, not by distro
        'user'    -- installed in user site or venv

    Detection order:
    1. INSTALLER file with known distro value (apt, dpkg, rpm etc)
    2. Missing WHEEL file -- pip always writes WHEEL; distro installs often don't
    3. Path-based fallback
    """
    # 1. Check INSTALLER file -- explicit distro marker
    try:
        installer = (dist.read_text('INSTALLER') or '').strip().lower()
        if installer in _DISTRO_INSTALLERS:
            return 'distro'
        is_pip_installed = installer in ('pip', 'uv', 'poetry', 'pdm', 'hatch')
    except Exception:
        is_pip_installed = False

    # 2. WHEEL file presence -- pip always writes it; distro installs often skip it
    #    This is the most reliable cross-distro signal (works on Slackware, Arch etc)
    if not is_pip_installed:
        try:
            wheel = dist.read_text('WHEEL')
            if wheel is None:
                # No WHEEL file -- not pip-installed
                return 'distro'
        except Exception:
            return 'distro'

    # 3. Path-based fallback for ambiguous cases
    # Note: if is_pip_installed is True we skip distro path check --
    # a known pip installer beats path heuristics (handles Slackware
    # where pip installs to /usr/lib/python3.12/site-packages)
    try:
        base = str(dist.locate_file(''))
    except Exception:
        base = ''

    if not is_pip_installed and any(p in base for p in _DISTRO_PATHS):
        return 'distro'
    if any(p in base for p in _ROOT_PIP_PATHS):
        return 'root'
    if '/usr/' in base and not '.local' in base:
        return 'root'  # system path but not distro-managed
    # User home or venv
    return 'user'


def _installed_version(installed_map, canon):
    """Extract version string from installed_map entry (handles dict format)."""
    entry = installed_map.get(canon)
    if entry is None:
        return None
    if isinstance(entry, dict):
        return entry.get('version')
    return entry  # backward compat


def _installed_origin(installed_map, canon):
    """Extract origin from installed_map entry. Returns 'distro', 'root', or 'user'."""
    entry = installed_map.get(canon)
    if entry is None:
        return None
    if isinstance(entry, dict):
        return entry.get('origin', 'user')
    return 'user'  # backward compat


def build_installed_map():
    """Build map of installed packages with installation origin.

    Returns dict of {canonical_name: {'version': str, 'origin': str}}
    where origin is 'distro', 'root', or 'user'.
    """
    installed = {}
    for dist in importlib.metadata.distributions():
        name = dist.metadata.get("Name")
        if name:
            origin = _classify_dist(dist)
            installed[canonicalize_name(name)] = {
                'version': dist.version,
                'origin': origin,
            }
    return installed


# ---------------------------------------------------------------------------
# VERSION COMPARISON
# ---------------------------------------------------------------------------

def compare_versions(installed_version, latest_version):
    """Compare versions. Returns: -1 (newer), 0 (equal/unknown), 1 (outdated)."""
    if not installed_version or not latest_version:
        return 0

    if Version:
        try:
            return (
                Version(latest_version) > Version(installed_version)
            ) - (
                Version(latest_version) < Version(installed_version)
            )
        except InvalidVersion:
            return 0

    def norm(v):
        parts = []
        for p in v.split("."):
            if p.isdigit():
                parts.append(int(p))
            else:
                return None
        return parts

    a = norm(installed_version)
    b = norm(latest_version)
    if a is None or b is None:
        return 0

    return (b > a) - (b < a)


def installed_state(installed_map, name, latest):
    """Installed state of one package: the single place status is worked out.

    Returns the row fields {installed, status, origin, status_lines} for
    `name` given the latest known version. Status is Outdated, Newer,
    Installed or Not Installed. The origin tag ([D] distro, [S] system) is
    part of status_lines only, never of status.
    """
    canon = canonicalize_name(name)
    installed_version = _installed_version(installed_map, canon)
    if not installed_version:
        return {"installed": None, "status": "Not Installed", "origin": None, "status_lines": []}
    origin = _installed_origin(installed_map, canon)
    origin_tag = ""
    if origin == "distro":
        origin_tag = " [D]"
    elif origin == "root" and not _is_root:
        origin_tag = " [S]"
    cmp = compare_versions(installed_version, latest)
    status = "Outdated" if cmp > 0 else ("Newer" if cmp < 0 else "Installed")
    return {
        "installed": installed_version,
        "status": status,
        "origin": origin,
        "status_lines": [f"({installed_version})", status + origin_tag],
    }


def _is_stale_nothing(entry):
    """A cached lookup that found nothing (unknown version, no summary) older than a day.

    Versions before this one also stored failed requests this way, so such entries are
    tried again; a package PyPI really has no page for costs one small request a day."""
    return (entry.get("version") == VERSION_UNKNOWN and not entry.get("summary")
            and time.time() - entry.get("fetched", 0) > RETRY_UNKNOWN_AFTER)


def _result_row(installed_map, name, latest, summary):
    """One search result row: the only place a row is assembled."""
    row = {"name": name, "latest": latest, "summary": summary}
    row.update(installed_state(installed_map, name, latest))
    return row


def refresh_installed_state(rows, installed_map):
    """Re-work the installed state of already-found rows, in place, with no search.

    Used after pip changes what is installed: nothing needs re-searching,
    only the installed state of the rows already on screen (the package
    acted on, and any dependency pip installed, updated or removed with it).
    """
    for row in rows:
        latest = row.get("latest")
        if latest in (None, "unknown"):
            latest = _installed_version(installed_map, canonicalize_name(row["name"])) or latest
        row.update(installed_state(installed_map, row["name"], latest))
    return rows


# ---------------------------------------------------------------------------
# SEARCH MATCHING
# ---------------------------------------------------------------------------

def _normalize_name(name):
    """Normalize package name for comparison."""
    return name.lower().replace("-", "_").replace(".", "_")


def _is_explicit_match(query, pkg_name):
    """Exact name match."""
    return _normalize_name(query) == _normalize_name(pkg_name)


def _is_fuzzy_match(query, pkg_name):
    """Substring match against name."""
    return _normalize_name(query) in _normalize_name(pkg_name)


# ---------------------------------------------------------------------------
# BASIC SEARCH (Fast, Name-Only)
# ---------------------------------------------------------------------------

_SEPARATORS = str.maketrans("-.", "__")
FEW_NAMES = 20


def names_in_index(names, projects):
    """The given names that exist in the index (case, - _ . ignored); names keep their spelling.

    The index holds about a million names. For a few typed names it is joined into one string
    and searched in C (0.1 s); for many names a set is built (0.4 s). Same rule as _normalize_name."""
    if len(names) > FEW_NAMES:
        known = {_normalize_name(p["name"]) for p in projects}
        return [n for n in names if _normalize_name(n) in known]
    blob = "\n" + "\n".join(p["name"] for p in projects).lower().translate(_SEPARATORS) + "\n"
    return [n for n in names if "\n" not in n and f"\n{_normalize_name(n)}\n" in blob]


def recheck_index_for_names(names, projects):
    """A typed exact name that is not in the index may be a brand new package.

    Ask PyPI once more, but only if our copy is older than MISSING_NAME_RECHECK
    (a conditional request: a 304 reply costs almost nothing). Returns the projects to use."""
    if projects and len(names_in_index(names, projects)) < len(names):
        return fetch_index(max_age=MISSING_NAME_RECHECK, timeout=5)   # best effort, never a long wait
    return projects


class IndexUnavailable(Exception):
    """First run with no network: there is no package index to search yet."""

    def __init__(self):
        super().__init__("Could not fetch the PyPI package index on first run. "
                         "Check your network connection and try again.")


def unified_search(query, projects, installed_map, explicit=False, override_limit=False, no_fetch=False, or_search=False):
    """Unified search: name-first with opportunistic metadata search.
    
    1. Name matching against ALL packages (simple_index.json)
    2. Opportunistic summary matching against cached metadata
    3. Fetch metadata on-demand for name matches
    4. Cache worker continues building in background
    
    Args:
        query: Either a string (search term) OR a list (specific package names to fetch)
    """
    # Handle query as list (specific packages) or string (search term)
    if isinstance(query, list) and or_search:
        # OR search: each term is a separate match (exact with --explicit), results unioned
        matches = _is_explicit_match if explicit else _is_fuzzy_match
        seen = set()
        name_matches = []
        for term in query:
            t = term.strip().lower()
            if not t:
                continue
            for p in projects:
                name = p["name"]
                if matches(t, name) and name not in seen:
                    seen.add(name)
                    name_matches.append(name)
    elif isinstance(query, list):
        # Exact list lookup (--packages, or the generated installed list)
        name_matches = query
        if not no_fetch and projects:
            # Typed names (--packages) must exist on PyPI, whatever the Explicit toggle says.
            # The generated installed list (cache only, no_fetch) is left alone: it may
            # hold local packages that are not in the index.
            name_matches = names_in_index(query, projects)
    else:
        # Query is a string - do normal fuzzy/explicit matching
        q = query.strip().lower()
        name_matches = []
        
        # STEP 1: Match against package NAMES in full index
        for p in projects:
            name = p["name"]
            
            if q:  # If query provided, apply filtering
                if explicit:
                    if not _is_explicit_match(q, name):
                        continue
                else:
                    if not _is_fuzzy_match(q, name):
                        continue
            # Empty query: include everything
            
            name_matches.append(name)
    
    # Load existing cache (if any) for opportunistic metadata search
    try:
        db, _ = load_metadata_db_with_index()
        version_cache = load_version_cache()  # Load versions too
    except Exception:
        db = {}
        version_cache = {}
    
    # STEP 2: Opportunistic metadata search (only if we have query and cache)
    metadata_matches = set()
    if not isinstance(query, list) and query.strip() and db:
        q = query.strip().lower()
        for canonical, pkg in db.items():
            name = pkg["name"]
            summary = pkg.get("summary", "")
            
            # Skip if already matched by name
            if name in name_matches:
                continue
            
            # Check if query is in summary
            if not explicit and q in summary.lower():
                metadata_matches.add(name)
    
    # Combine matches: name matches first, then metadata matches
    all_matches = list(name_matches) + list(metadata_matches)

    # Trim to display limit before doing any work -- no point fetching beyond what's shown
    display_limit = None if override_limit else MAX_RESULTS
    if display_limit is not None:
        all_matches = all_matches[:display_limit]

    # Build results from cache + fetch missing
    results = []
    to_fetch = []

    for name in all_matches:
        canon = canonicalize_name(name)
        cached = _meta_entry_get(db, canon)
        if cached and _is_stale_nothing(cached):
            cached = None   # found nothing last time: ask again
            version_cache.pop(canon, None)

        if cached:
            # Use cached data
            installed_version = _installed_version(installed_map, canon)
            
            # Get version from version cache (or fallback)
            if canon in version_cache:
                latest = version_cache[canon]
            elif "version" in cached:
                # Fallback: old format
                latest = cached.get("version", "unknown")
            elif installed_version:
                latest = installed_version
            else:
                latest = "unknown"
            
            results.append(_result_row(installed_map, name, latest, cached.get("summary", "")))
        else:
            # Not in local cache -- queue for live fetch if result set is small enough.
            # For broad searches (hundreds of matches) we never live-fetch -- name-only is fine.
            # For narrow/specific searches (few matches) we do fetch so the user gets real data.
            to_fetch.append(name)

    # Live-fetch cache misses -- already capped to display_limit entries above.
    # Rate-limited: small sleep between requests to be polite to PyPI.
    FETCH_RATE_DELAY = 0.15  # seconds between requests (~6-7/sec max)
    if to_fetch and not no_fetch:
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = {}
            for i, name in enumerate(to_fetch):
                if i > 0:
                    time.sleep(FETCH_RATE_DELAY)
                futures[executor.submit(fetch_single_metadata, name)] = name

            for future in as_completed(futures):
                pkg = future.result()
                if not pkg:
                    continue

                name = pkg["name"]
                canon = canonicalize_name(name)
                latest = pkg.get("version", "unknown")
                summary = pkg.get("summary", "")

                if not pkg.get("failed"):
                    _meta_entry_set(db, canon, name, latest, summary)

                results.append(_result_row(installed_map, name, latest, summary))

        # Persist newly fetched metadata
        try:
            _save_incremental_progress(db)
        except Exception:
            pass

    elif to_fetch:
        # no_fetch=True (--installed/--outdated mode) -- emit name-only results for cache misses
        for name in to_fetch:
            results.append(_result_row(installed_map, name, "?", ""))

    results.sort(key=lambda r: r["name"].lower())
    return results

def fetch_single_metadata(name, session=None):
    """Fetch metadata for one package.

    Returns {name, version, summary}. Two kinds of "nothing": version "unknown" means PyPI
    answered 404 (safe to remember); version "offline" with failed=True means PyPI could not be
    asked, which says nothing about the package, so callers must not remember it.

    Args:
        name: Package name
        session: Optional requests.Session for connection reuse (recommended for batch fetching)
    """
    try:
        requester = session if session else requests
        r = requester.get(META_URL.format(name=name), timeout=5)
        r.raise_for_status()
        info = r.json().get("info", {})
        return {
            "name": name,
            "version": info.get("version", VERSION_UNKNOWN),
            "summary": (info.get("summary") or "").strip(),
        }
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 404:
            return {"name": name, "version": VERSION_UNKNOWN, "summary": ""}
        return {"name": name, "version": VERSION_OFFLINE, "summary": "", "failed": True}
    except Exception:
        return {"name": name, "version": VERSION_OFFLINE, "summary": "", "failed": True}


# ---------------------------------------------------------------------------
# SEARCH PLAN (single source of truth for every front end)
# ---------------------------------------------------------------------------

def plan_search(words=None, packages=None, installed=False, outdated=False):
    """Turn what the user typed into the search parameters gather_packages needs.

    Used by the CLI, --raw and the TUI so they can never disagree.

    words:    list of words, or one string (split on whitespace)
    packages: explicit exact-lookup names (--packages), or None
    installed / outdated: filter flags; with no query they search only the
              installed packages, from cache, without touching PyPI

    Returns (query, or_search, no_live_fetch):
        --packages           -> list of exact names
        several words        -> list, inclusive OR search
        one word             -> lowercase string, normal substring search
        nothing + filter     -> every installed package name, cache only
    """
    if isinstance(words, str):
        words = words.split()
    words = words or []
    or_search = False
    no_live_fetch = False
    if packages:
        # each package once, in the order given (Requests, requests and REQUESTS are one package)
        first_seen = {}
        for p in packages:
            first_seen.setdefault(_normalize_name(p), p.lower())
        query = list(first_seen.values())
    elif len(words) > 1:
        query = [w.lower() for w in words]
        or_search = True
    elif len(words) == 1:
        query = words[0].lower()
    else:
        query = ""
    if not query and (installed or outdated):
        query = list(build_installed_map().keys())
        no_live_fetch = True
    return query, or_search, no_live_fetch


def query_label(query, or_search=False, generated=False):
    """How a search query is shown in a banner (TUI and --raw share this).

    generated: the query is the installed-package list built by plan_search,
               not something the user typed, so name it instead of printing it.
    Returns "" for an empty query; callers pick their own wording for that.
    """
    if generated:
        return "installed packages"
    if isinstance(query, list):
        return (" OR " if or_search else ", ").join(query)
    return query or ""


# ---------------------------------------------------------------------------
# MAIN SEARCH FUNCTION
# ---------------------------------------------------------------------------

def gather_packages(
    query,
    force_refresh=False,
    explicit=False,
    override_limit=False,
    progress_callback=None,
    no_live_fetch=False,
    or_search=False,
):
    """Search PyPI packages.
    
    Uses unified search: name-first with opportunistic metadata matching.
    
    Returns: (results, is_basic_mode, cache_percent)
        - results: List of package dicts
        - is_basic_mode: Always False now (unified search)
        - cache_percent: 0-100, percentage of PyPI cached
    """
    def progress(msg):
        if progress_callback:
            progress_callback(msg)

    # When query is a list of specific package names (e.g. --installed mode),
    # skip fetch_index entirely -- the full 500K index is irrelevant.
    if isinstance(query, list):
        progress("Searching")
        installed_map = build_installed_map()
        _, cache_percent = is_cache_complete()
        typed_names = not or_search and not no_live_fetch   # --packages
        if or_search or typed_names:
            # OR search needs the full index for matching, and typed exact names
            # are checked against it so unknown ones show nothing
            projects = fetch_index(force_refresh)
            if not projects:
                raise IndexUnavailable()
            if typed_names or (or_search and explicit):
                projects = recheck_index_for_names(query, projects)
        else:
            projects = []
        results = unified_search(query, projects, installed_map, explicit, override_limit, no_fetch=no_live_fetch, or_search=or_search)
        searched_names = [r["name"] for r in results]
        start_cache_worker(searched_names)
        return results, False, cache_percent

    progress("Loading package index")
    first_run = not INDEX_CACHE_FILE.exists()
    if first_run:
        progress("First run: fetching package index from PyPI (one-time, ~40MB)...")
    projects = fetch_index(force_refresh)
    if explicit and query.strip():
        projects = recheck_index_for_names([query.strip()], projects)

    if first_run and not projects:
        raise IndexUnavailable()
    
    progress("Checking installed packages")
    installed_map = build_installed_map()
    
    # Check cache completeness (for display purposes only)
    _, cache_percent = is_cache_complete()
    
    # Always use unified search (name + opportunistic metadata)
    progress("Searching")
    results = unified_search(query, projects, installed_map, explicit, override_limit)
    
    # Start cache worker to build/update cache in background
    searched_names = [r["name"] for r in results]
    start_cache_worker(searched_names)

    # Warn if metacache is empty -- description search won't work yet
    if cache_percent == 0 and results:
        import sys
        print(
            "Note: metadata cache is still building -- results show package names only.\n"
            "Description search will improve over the next few days.",
            file=sys.stderr
        )

    return results, False, cache_percent



