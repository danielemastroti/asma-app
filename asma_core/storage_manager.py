"""
ASMA Accordi Next Generation - Two-Layer Storage Engine
Layer 1: In-Memory SQLite index for ultra-fast multi-criteria querying (< 2ms)
Layer 2: Partitioned JSON file persistence with GitHub Gist synchronization adapter.
Conforms to SRS Cap. 4, 7, 10, 15, 18, 22 and Blueprint CRIT-04.
"""

from __future__ import annotations
import os
import json
import re
import sqlite3
import threading
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any, Optional, Tuple

from asma_core.models import (
    Song, Repertoire, Setlist, LiveEvent, Revision, LockStatus,
    current_iso_timestamp, generate_uuid
)
from asma_core.audit_logger import AuditLogger
from asma_core.lock_manager import LockManager
from asma_core.gist_client import GistClient
from asma_core.turso_client import TursoClient


def _parse_iso_ts(val: Optional[str]) -> datetime:
    if not val:
        return datetime.min.replace(tzinfo=timezone.utc)
    s = str(val).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return datetime.min.replace(tzinfo=timezone.utc)


class StorageManager:
    """
    Two-layer Storage Engine for ASMA 2.0.
    In-memory SQLite index cache + Local JSON Storage + GitHub Gist Adapter.
    """
    _instance: Optional[StorageManager] = None
    _singleton_lock = threading.Lock()

    def __new__(cls, data_dir: Optional[str] = None) -> StorageManager:
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._init_storage(data_dir)
            return cls._instance

    def _init_storage(self, data_dir: Optional[str] = None) -> None:
        self._mutex = threading.Lock()
        self._base_dir = data_dir or os.path.join(os.path.dirname(__file__), "..", "data")
        self._songs_dir = os.path.join(self._base_dir, "songs")
        self._revs_dir = os.path.join(self._base_dir, "revisions")
        self._trash_dir = os.path.join(self._base_dir, "trash")

        for d in [self._base_dir, self._songs_dir, self._revs_dir, self._trash_dir]:
            os.makedirs(d, exist_ok=True)

        self._repertoires_file = os.path.join(self._base_dir, "repertoires.json")
        self._setlists_file = os.path.join(self._base_dir, "setlists.json")
        self._events_file = os.path.join(self._base_dir, "live_events.json")
        self._config_file = os.path.join(self._base_dir, "system_config.json")

        self.audit = AuditLogger(os.path.join(self._base_dir, "audit_trail.jsonl"))
        self.lock_mgr = LockManager()
        self.gist_client = GistClient()
        self.turso_client = TursoClient()

        # Initialize In-Memory SQLite Index
        self._db_conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._db_conn.row_factory = sqlite3.Row
        self._init_sqlite_schema()
        self._load_all_into_index()

        # Initial automatic cloud synchronization (prevent data loss on cloud deploy/restart)
        default_base = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data"))
        if data_dir is None and os.path.abspath(self._base_dir) == default_base and (self.turso_client.is_configured or self.gist_client.is_configured):
            try:
                if self.turso_client.is_configured:
                    self.turso_client.init_schema()
                self.sync_from_cloud()
            except Exception:
                pass

    def _init_sqlite_schema(self) -> None:
        with self._db_conn:
            self._db_conn.execute("""
                CREATE TABLE IF NOT EXISTS songs_index (
                    uuid TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    artist TEXT,
                    author TEXT,
                    genre TEXT,
                    year INTEGER,
                    duration_seconds INTEGER,
                    bpm INTEGER,
                    time_signature TEXT,
                    capo INTEGER,
                    key_original TEXT,
                    key_current TEXT,
                    notation_system TEXT,
                    tags TEXT,
                    current_revision INTEGER,
                    created_at TEXT,
                    updated_at TEXT,
                    is_deleted INTEGER DEFAULT 0,
                    repertoire_uuids TEXT,
                    aml_content TEXT,
                    completeness_status TEXT DEFAULT 'NON_VERIFICATO',
                    completeness_ratio REAL,
                    official_lyrics TEXT,
                    previous_content TEXT,
                    previous_status TEXT,
                    previous_ratio REAL
                )
            """)
            for col_name, col_type in [
                ("aml_content", "TEXT"),
                ("completeness_status", "TEXT DEFAULT 'NON_VERIFICATO'"),
                ("completeness_ratio", "REAL"),
                ("official_lyrics", "TEXT"),
                ("previous_content", "TEXT"),
                ("previous_status", "TEXT"),
                ("previous_ratio", "REAL"),
            ]:
                try:
                    self._db_conn.execute(f"ALTER TABLE songs_index ADD COLUMN {col_name} {col_type}")
                except Exception:
                    pass
            self._db_conn.execute("CREATE INDEX IF NOT EXISTS idx_title ON songs_index(title)")
            self._db_conn.execute("CREATE INDEX IF NOT EXISTS idx_key ON songs_index(key_current)")
            self._db_conn.execute("CREATE INDEX IF NOT EXISTS idx_bpm ON songs_index(bpm)")
            self._db_conn.execute("CREATE INDEX IF NOT EXISTS idx_genre ON songs_index(genre)")

    def _load_all_into_index(self) -> None:
        """Loads all existing song files from disk into the in-memory SQLite index, filtering out tombstones and deduplicating by title."""
        repertoires = self.list_repertoires()
        song_rep_map: Dict[str, List[str]] = {}
        for r in repertoires:
            for s_id in r.song_uuids:
                song_rep_map.setdefault(s_id, []).append(r.uuid)

        if not os.path.exists(self._songs_dir):
            return

        # Tombstones: identify all soft-deleted songs in trash
        deleted_song_uuids = set()
        if os.path.exists(self._trash_dir):
            for f in os.listdir(self._trash_dir):
                if f.startswith("song_") and f.endswith(".json"):
                    deleted_song_uuids.add(f[5:-5])

        with self._db_conn:
            self._db_conn.execute("DELETE FROM songs_index")
            loaded_songs: List[Tuple[Song, str]] = []
            for filename in os.listdir(self._songs_dir):
                if filename.endswith(".json"):
                    filepath = os.path.join(self._songs_dir, filename)
                    try:
                        with open(filepath, "r", encoding="utf-8") as f:
                            data = json.load(f)
                            song = Song.from_dict(data)
                            if song.uuid in deleted_song_uuids:
                                # Clean lingering file from songs_dir and mark deleted in index
                                try:
                                    os.remove(filepath)
                                except Exception:
                                    pass
                                self._upsert_index_record(song, song_rep_map.get(song.uuid, []), is_deleted=1)
                            else:
                                loaded_songs.append((song, filepath))
                    except Exception:
                        pass

            # Index all active songs independently (same title across official vs personal repertoires is allowed)
            for song, _ in loaded_songs:
                reps = song_rep_map.get(song.uuid, [])
                self._upsert_index_record(song, reps, is_deleted=0)

    def reload_from_disk(self) -> None:
        """Forces full reload of in-memory SQLite index from JSON files on disk."""
        with self._mutex:
            self._load_all_into_index()

    def _upsert_index_record(self, song: Song, repertoire_uuids: Optional[List[str]] = None, is_deleted: int = 0) -> None:
        reps_str = json.dumps(repertoire_uuids or [])
        tags_str = ",".join(song.tags)
        clean_title = (song.title or "").strip().upper()
        if "'" in clean_title and (clean_title.count("'") > 2 or (clean_title.startswith("'") and clean_title.endswith("'"))):
            clean_title = clean_title.replace("'", "").strip().upper()
            if "IM A BELIEVER" in clean_title:
                clean_title = "I'M A BELIEVER"
            elif "HANNO UCCISO LUOMO RAGNO" in clean_title:
                clean_title = "HANNO UCCISO L'UOMO RAGNO"
        status_val = getattr(song, "completeness_status", "NON_VERIFICATO") or "NON_VERIFICATO"
        ratio_val = getattr(song, "completeness_ratio", None)
        if clean_title and "medley" in clean_title.lower():
            status_val = "MEDLEY"
            if ratio_val is None:
                ratio_val = 1.0

        with self._db_conn:
            self._db_conn.execute("""
                INSERT OR REPLACE INTO songs_index (
                    uuid, title, artist, author, genre, year,
                    duration_seconds, bpm, time_signature, capo,
                    key_original, key_current, notation_system, tags,
                    current_revision, created_at, updated_at, is_deleted,
                    repertoire_uuids, aml_content, completeness_status, completeness_ratio,
                    official_lyrics, previous_content, previous_status, previous_ratio
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                song.uuid, clean_title, song.artist, song.author, song.genre, song.year,
                song.duration_seconds, song.bpm, song.time_signature, song.capo,
                song.key_original, song.key_current, song.notation_system, tags_str,
                song.current_revision, song.created_at, song.updated_at, is_deleted, reps_str,
                song.aml_content or "",
                status_val,
                ratio_val,
                getattr(song, "official_lyrics", "") or "",
                getattr(song, "previous_content", "") or "",
                getattr(song, "previous_status", "") or "",
                getattr(song, "previous_ratio", None)
            ))

    def _delete_index_record(self, song_uuid: str) -> None:
        with self._db_conn:
            self._db_conn.execute("DELETE FROM songs_index WHERE uuid = ?", (song_uuid,))

    # --- SONGS CRUD ---

    def save_song(
        self,
        song: Song,
        user_email: str = "system",
        user_name: str = "System",
        revision_comment: str = "Salvataggio brano",
        preserve_timestamps: bool = False,
        bump_revision: bool = True
    ) -> Song:
        """
        Saves a song, registers an immutable revision, updates in-memory index, and writes to disk.
        """
        with self._mutex:
            if not preserve_timestamps:
                song.updated_at = current_iso_timestamp()
            if song.title:
                song.title = song.title.strip().upper()
                if "medley" in song.title.lower():
                    song.completeness_status = "MEDLEY"
                    song.completeness_ratio = 1.0
            if song.aml_content:
                song.aml_content = re.sub(
                    r'\{(?:title|t):\s*([^}]+)\}',
                    lambda m: f"{{title: {m.group(1).strip().upper()}}}",
                    song.aml_content,
                    flags=re.IGNORECASE
                )
                from asma_core.ai_service import BandAIService
                if not BandAIService.has_explicit_sections(song.aml_content):
                    song.aml_content = BandAIService.auto_assign_sections(song.aml_content, song.title, song.artist)

            if bump_revision:
                existing_revs = self.get_revisions_for_song(song.uuid)
                if existing_revs:
                    next_rev_num = max(r.revision_number for r in existing_revs) + 1
                else:
                    song_path = os.path.join(self._songs_dir, f"{song.uuid}.json")
                    if os.path.exists(song_path) and song.current_revision and song.current_revision > 1:
                        next_rev_num = song.current_revision + 1
                    else:
                        next_rev_num = 1
                song.current_revision = next_rev_num
            else:
                next_rev_num = song.current_revision or 1

            # Save song JSON
            song_path = os.path.join(self._songs_dir, f"{song.uuid}.json")
            with open(song_path, "w", encoding="utf-8") as f:
                json.dump(song.to_dict(), f, indent=2, ensure_ascii=False)

            # Save revision snapshot if revision is bumped
            if bump_revision:
                rev = Revision(
                    song_uuid=song.uuid,
                    revision_number=next_rev_num,
                    author_email=user_email,
                    author_name=user_name,
                    comment=revision_comment,
                    aml_snapshot=song.aml_content,
                    timestamp=song.updated_at
                )
                self._save_revision(rev)

            # Preserve existing repertoire memberships in SQLite Index
            song_reps = [r.uuid for r in self.list_repertoires() if song.uuid in r.song_uuids]
            self._upsert_index_record(song, repertoire_uuids=song_reps, is_deleted=0)

            # Audit
            self.audit.log(
                action="UPDATE" if next_rev_num > 1 else "CREATE",
                entity_type="SONG",
                entity_id=song.uuid,
                user_email=user_email,
                user_name=user_name,
                details={"title": song.title, "revision": next_rev_num, "key": song.key_current}
            )

            self._trigger_background_gist_sync("SINGLE_SONG", song=song)
            return song

    def can_add_song_to_repertoire(
        self,
        repertoire_uuid: str,
        song_title: str,
        exclude_song_uuid: Optional[str] = None
    ) -> Tuple[bool, str]:
        """Checks if a song title can be added to a repertoire without violating the rule:
        No two different versions of the same song in the SAME repertoire.
        (Two different versions in DIFFERENT repertoires are permitted)."""
        reps = self.list_repertoires()
        target_rep = next((r for r in reps if r.uuid == repertoire_uuid), None)
        if not target_rep:
            return False, "Repertorio non trovato."

        clean_title = song_title.strip().upper()
        for s_id in target_rep.song_uuids:
            if exclude_song_uuid and s_id == exclude_song_uuid:
                continue
            s = self.get_song(s_id)
            if s and s.title.strip().upper() == clean_title:
                return False, f"Nel repertorio '{target_rep.name}' esiste già un brano intitolato '{s.title.upper()}'. Nello stesso repertorio non possono coesistere due versioni con lo stesso titolo."
        return True, ""

    def get_song(self, song_uuid: str) -> Optional[Song]:
        """Retrieves a song by UUID."""
        song_path = os.path.join(self._songs_dir, f"{song_uuid}.json")
        if not os.path.exists(song_path):
            return None
        try:
            with open(song_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return Song.from_dict(data)
        except Exception:
            return None

    def list_songs(self, include_deleted: bool = False) -> List[Dict[str, Any]]:
        """Fast listing of all songs from in-memory SQLite index in case-insensitive alphabetical order, deduplicated by title."""
        query = "SELECT * FROM songs_index WHERE is_deleted = 0 ORDER BY title COLLATE NOCASE ASC"
        if include_deleted:
            query = "SELECT * FROM songs_index ORDER BY title COLLATE NOCASE ASC"
        cursor = self._db_conn.cursor()
        rows = cursor.execute(query).fetchall()
        results = [dict(r) for r in rows]
        if not include_deleted:
            seen_combos = set()
            unique_results = []
            for r in results:
                # Deduplicate only identical trimmed titles to avoid collapsing distinct titles (e.g. 'MEDLEY ROCK' vs 'MEDLEY-ROCK')
                title_key = (r.get("title") or "").strip().upper()
                raw_reps = r.get("repertoire_uuids") or "[]"
                try:
                    reps_list = tuple(sorted(json.loads(raw_reps)))
                except Exception:
                    reps_list = ()
                combo_key = (title_key, reps_list) if reps_list else (title_key, r.get("uuid"))
                if combo_key not in seen_combos:
                    seen_combos.add(combo_key)
                    unique_results.append(r)
            return unique_results
        return results

    def delete_song(
        self,
        song_uuid: str,
        user_email: str = "system",
        user_name: str = "System"
    ) -> bool:
        """Soft-deletes a song by moving it to the trash folder (30-day retention)."""
        with self._mutex:
            song = self.get_song(song_uuid)
            if not song:
                return False

            src_path = os.path.join(self._songs_dir, f"{song_uuid}.json")
            trash_path = os.path.join(self._trash_dir, f"song_{song_uuid}.json")

            trash_meta = {
                "deleted_at": current_iso_timestamp(),
                "entity_type": "SONG",
                "entity_uuid": song_uuid,
                "data": song.to_dict()
            }
            with open(trash_path, "w", encoding="utf-8") as f:
                json.dump(trash_meta, f, indent=2, ensure_ascii=False)

            if os.path.exists(src_path):
                os.remove(src_path)

            with self._db_conn:
                self._db_conn.execute("UPDATE songs_index SET is_deleted = 1 WHERE uuid = ?", (song_uuid,))

            # Remove soft-deleted song UUID from all active repertoires
            try:
                reps = self.list_repertoires()
                rep_mod = False
                for r in reps:
                    if song_uuid in r.song_uuids:
                        r.song_uuids = [sid for sid in r.song_uuids if sid != song_uuid]
                        r.updated_at = current_iso_timestamp()
                        rep_mod = True
                if rep_mod:
                    self._save_repertoires_file(reps)
                    self._load_all_into_index()
            except Exception:
                pass

            self.audit.log(
                action="DELETE",
                entity_type="SONG",
                entity_id=song_uuid,
                user_email=user_email,
                user_name=user_name,
                details={"title": song.title}
            )
            self._trigger_background_gist_sync("DELETE_SONG", song_uuid=song_uuid)
            return True

    def restore_song(
        self,
        song_uuid: str,
        user_email: str = "system",
        user_name: str = "System"
    ) -> Optional[Song]:
        """Restores a soft-deleted song from trash."""
        with self._mutex:
            trash_path = os.path.join(self._trash_dir, f"song_{song_uuid}.json")
            if not os.path.exists(trash_path):
                return None

            with open(trash_path, "r", encoding="utf-8") as f:
                trash_meta = json.load(f)

            song_data = trash_meta["data"]
            song = Song.from_dict(song_data)

            song_path = os.path.join(self._songs_dir, f"{song.uuid}.json")
            with open(song_path, "w", encoding="utf-8") as f:
                json.dump(song.to_dict(), f, indent=2, ensure_ascii=False)

            os.remove(trash_path)
            self._upsert_index_record(song)

            self.audit.log(
                action="RESTORE",
                entity_type="SONG",
                entity_id=song.uuid,
                user_email=user_email,
                user_name=user_name,
                details={"title": song.title}
            )
            self._trigger_background_gist_sync("ALL")
            return song

    def purge_song_permanently(
        self,
        song_uuid: str,
        user_email: str = "system",
        user_name: str = "System"
    ) -> bool:
        """Permanently deletes a song (active or soft-deleted in trash) and its revisions."""
        with self._mutex:
            song_path = os.path.join(self._songs_dir, f"{song_uuid}.json")
            if os.path.exists(song_path):
                os.remove(song_path)
            trash_path = os.path.join(self._trash_dir, f"song_{song_uuid}.json")
            if os.path.exists(trash_path):
                os.remove(trash_path)
            rev_file = os.path.join(self._revs_dir, f"rev_{song_uuid}.json")
            if os.path.exists(rev_file):
                os.remove(rev_file)
            self._delete_index_record(song_uuid)
            self.audit.log("PURGE", "SONG", song_uuid, user_email, user_name, {})
            return True

    def list_deleted_songs(self) -> list:
        """Lists all soft-deleted songs currently in trash."""
        deleted = []
        if not os.path.exists(self._trash_dir):
            return []
        for f in os.listdir(self._trash_dir):
            if f.startswith("song_") and f.endswith(".json"):
                try:
                    with open(os.path.join(self._trash_dir, f), "r", encoding="utf-8") as fp:
                        meta = json.load(fp)
                        deleted.append(meta)
                except Exception:
                    pass
        deleted.sort(key=lambda x: x.get("deleted_at", ""), reverse=True)
        return deleted

    def empty_trash(
        self,
        user_email: str = "system",
        user_name: str = "System"
    ) -> int:
        """Permanently purges all items currently in trash."""
        with self._mutex:
            count = 0
            if os.path.exists(self._trash_dir):
                for f in os.listdir(self._trash_dir):
                    if f.endswith(".json"):
                        try:
                            os.remove(os.path.join(self._trash_dir, f))
                            count += 1
                        except Exception:
                            pass
            self.audit.log("PURGE_ALL", "TRASH", "all", user_email, user_name, {"purged_count": count})
            return count

    # --- TAGS MANAGEMENT (SRS Cap. 4.3 & 17.30) ---

    def list_all_tags(self) -> Dict[str, int]:
        """Returns all distinct tags across active songs mapped to their usage count."""
        tag_counts: Dict[str, int] = {}
        for s_dict in self.list_songs(include_deleted=False):
            song = self.get_song(s_dict["uuid"])
            if song and song.tags:
                for t in song.tags:
                    clean_t = t.strip()
                    if clean_t:
                        tag_counts[clean_t] = tag_counts.get(clean_t, 0) + 1
        return dict(sorted(tag_counts.items(), key=lambda x: x[0]))

    def rename_tag_globally(
        self,
        old_tag: str,
        new_tag: str,
        user_email: str = "system",
        user_name: str = "System"
    ) -> int:
        """Renames or merges a tag across all active songs."""
        old_clean = old_tag.strip()
        new_clean = new_tag.strip()
        if not old_clean or not new_clean or old_clean == new_clean:
            return 0

        updated_count = 0
        for s_dict in self.list_songs(include_deleted=False):
            song = self.get_song(s_dict["uuid"])
            if song and old_clean in song.tags:
                new_tags: List[str] = []
                for t in song.tags:
                    t_str = t.strip()
                    if t_str == old_clean:
                        if new_clean not in new_tags:
                            new_tags.append(new_clean)
                    elif t_str not in new_tags:
                        new_tags.append(t_str)
                song.tags = new_tags
                self.save_song(song, user_email, user_name, f"Ridenominazione tag '{old_clean}' -> '{new_clean}'")
                updated_count += 1

        self.audit.log("RENAME_TAG", "SYSTEM", old_clean, user_email, user_name, {
            "old_tag": old_clean,
            "new_tag": new_clean,
            "updated_songs": updated_count
        })
        return updated_count

    def delete_tag_globally(
        self,
        target_tag: str,
        user_email: str = "system",
        user_name: str = "System"
    ) -> int:
        """Removes a tag from all active songs."""
        clean_tag = target_tag.strip()
        if not clean_tag:
            return 0

        updated_count = 0
        for s_dict in self.list_songs(include_deleted=False):
            song = self.get_song(s_dict["uuid"])
            if song and clean_tag in song.tags:
                song.tags = [t.strip() for t in song.tags if t.strip() != clean_tag]
                self.save_song(song, user_email, user_name, f"Rimozione globale tag '{clean_tag}'")
                updated_count += 1

        self.audit.log("DELETE_TAG", "SYSTEM", clean_tag, user_email, user_name, {
            "tag": clean_tag,
            "updated_songs": updated_count
        })
        return updated_count

    def add_tag_to_songs(
        self,
        tag: str,
        song_uuids: List[str],
        user_email: str = "system",
        user_name: str = "System"
    ) -> int:
        """Applies a tag to multiple songs in bulk."""
        clean_tag = tag.strip()
        if not clean_tag:
            return 0

        count = 0
        for uid in song_uuids:
            song = self.get_song(uid)
            if song and clean_tag not in song.tags:
                song.tags.append(clean_tag)
                self.save_song(song, user_email, user_name, f"Assegnazione tag '{clean_tag}'")
                count += 1
        return count

    # --- SEARCH & FILTER (SQL in-memory < 2ms) ---

    def search_songs(
        self,
        query_text: Optional[str] = None,
        key: Optional[str] = None,
        bpm_min: Optional[int] = None,
        bpm_max: Optional[int] = None,
        genre: Optional[str] = None,
        tag: Optional[str] = None,
        repertoire_uuid: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Ultra-fast multi-criteria search executed against in-memory SQLite."""
        conditions = ["is_deleted = 0"]
        params: List[Any] = []

        if query_text and query_text.strip():
            clean_q = f"%{query_text.strip()}%"
            conditions.append("(title LIKE ? OR artist LIKE ? OR author LIKE ?)")
            params.extend([clean_q, clean_q, clean_q])

        if key and key.strip():
            k_raw = key.strip()
            variants = {k_raw, k_raw.upper(), k_raw.capitalize()}
            try:
                from asma_core.music_engine import MusicEngine
                ita_v = MusicEngine.convert_notation(k_raw, "ITA")
                int_v = MusicEngine.convert_notation(k_raw, "INT")
                if ita_v:
                    variants.add(ita_v)
                if int_v:
                    variants.add(int_v)
            except Exception:
                pass
            v_list = list(variants)
            placeholders = ", ".join(["?"] * len(v_list))
            conditions.append(f"(key_current IN ({placeholders}) OR key_original IN ({placeholders}))")
            params.extend(v_list)
            params.extend(v_list)

        if bpm_min is not None:
            conditions.append("bpm >= ?")
            params.append(bpm_min)

        if bpm_max is not None:
            conditions.append("bpm <= ?")
            params.append(bpm_max)

        if genre and genre.strip():
            conditions.append("genre LIKE ?")
            params.append(f"%{genre.strip()}%")

        if tag and tag.strip():
            conditions.append("tags LIKE ?")
            params.append(f"%{tag.strip()}%")

        if repertoire_uuid and repertoire_uuid.strip():
            conditions.append("repertoire_uuids LIKE ?")
            params.append(f"%{repertoire_uuid.strip()}%")

        where_clause = " AND ".join(conditions)
        sql = f"SELECT * FROM songs_index WHERE {where_clause} ORDER BY title ASC"

        cursor = self._db_conn.cursor()
        rows = cursor.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    # --- REVISIONS ---

    def _save_revision(self, revision: Revision) -> None:
        rev_file = os.path.join(self._revs_dir, f"rev_{revision.song_uuid}.json")
        revs = []
        if os.path.exists(rev_file):
            try:
                with open(rev_file, "r", encoding="utf-8") as f:
                    revs = json.load(f)
            except Exception:
                revs = []
        revs.append(revision.to_dict())
        with open(rev_file, "w", encoding="utf-8") as f:
            json.dump(revs, f, indent=2, ensure_ascii=False)

    def get_revisions_for_song(self, song_uuid: str) -> List[Revision]:
        rev_file = os.path.join(self._revs_dir, f"rev_{song_uuid}.json")
        if not os.path.exists(rev_file):
            return []
        try:
            with open(rev_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                return [Revision.from_dict(r) for r in data]
        except Exception:
            return []

    def restore_revision(
        self,
        song_uuid: str,
        revision_number: int,
        user_email: str,
        user_name: str
    ) -> Optional[Song]:
        """Restores a previous snapshot revision of a song as a new current revision."""
        revs = self.get_revisions_for_song(song_uuid)
        target_rev = next((r for r in revs if r.revision_number == revision_number), None)
        if not target_rev:
            return None

        song = self.get_song(song_uuid)
        if not song:
            return None

        song.aml_content = target_rev.aml_snapshot
        restored_song = self.save_song(
            song,
            user_email=user_email,
            user_name=user_name,
            revision_comment=f"Rollback alla revisione #{revision_number}"
        )
        return restored_song

    # --- REPERTOIRES CRUD ---

    def list_repertoires(self) -> List[Repertoire]:
        if not os.path.exists(self._repertoires_file):
            # Create default repertoires
            defaults = [
                Repertoire(name="Working In Progress", description="Brani in fase di studio e arrangiamento"),
                Repertoire(name="Repertorio Definitivo", description="Brani pronti per l'esecuzione live"),
                Repertoire(name="Acustico", description="Arrangiamenti acustici da club")
            ]
            self._save_repertoires_file(defaults)
            return defaults

        # Tombstones: identify repertoires and songs currently in trash
        deleted_rep_uuids = set()
        deleted_song_uuids = set()
        if os.path.exists(self._trash_dir):
            for f in os.listdir(self._trash_dir):
                if f.startswith("repertoire_") and f.endswith(".json"):
                    deleted_rep_uuids.add(f[11:-5])
                elif f.startswith("song_") and f.endswith(".json"):
                    deleted_song_uuids.add(f[5:-5])

        active_song_uuids = set()
        if os.path.exists(self._songs_dir):
            for f in os.listdir(self._songs_dir):
                if f.endswith(".json"):
                    sid = f[:-5]
                    if sid not in deleted_song_uuids:
                        active_song_uuids.add(sid)

        try:
            with open(self._repertoires_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                active_reps = [
                    Repertoire.from_dict(d) for d in data
                    if d.get("uuid") not in deleted_rep_uuids
                ]
                needs_save = len(active_reps) != len(data)
                for r in active_reps:
                    if active_song_uuids:
                        cleaned = [sid for sid in r.song_uuids if sid in active_song_uuids]
                    else:
                        cleaned = [sid for sid in r.song_uuids if sid not in deleted_song_uuids]
                    if len(cleaned) != len(r.song_uuids):
                        r.song_uuids = cleaned
                        needs_save = True

                if needs_save:
                    try:
                        self._save_repertoires_file(active_reps)
                    except Exception:
                        pass
                return active_reps
        except Exception:
            return []

    def get_repertoire(self, repertoire_uuid: str) -> Optional[Repertoire]:
        """Retrieves a single repertoire by its UUID."""
        reps = self.list_repertoires()
        return next((r for r in reps if r.uuid == repertoire_uuid), None)

    def save_repertoire(self, repertoire: Repertoire, user_email: str = "system", user_name: str = "System") -> Repertoire:
        clean_name = repertoire.name.strip()
        if not clean_name:
            raise ValueError("Il nome del repertorio non può essere vuoto.")
        repertoire.name = clean_name

        reps = self.list_repertoires()
        # Enforce unique repertoire name (case-insensitive)
        for existing in reps:
            if existing.uuid != repertoire.uuid and existing.name.strip().lower() == clean_name.lower():
                raise ValueError(f"Un repertorio con il nome '{clean_name}' esiste già. I nomi dei repertori devono essere univoci.")

        reps = [r for r in reps if r.uuid != repertoire.uuid]
        repertoire.updated_at = current_iso_timestamp()
        reps.append(repertoire)
        self._save_repertoires_file(reps)
        self._load_all_into_index()
        self.audit.log("UPDATE", "REPERTOIRE", repertoire.uuid, user_email, user_name, {"name": repertoire.name})
        self._trigger_background_gist_sync("ALL")
        return repertoire

    def _save_repertoires_file(self, repertoires: List[Repertoire]) -> None:
        with open(self._repertoires_file, "w", encoding="utf-8") as f:
            json.dump([r.to_dict() for r in repertoires], f, indent=2, ensure_ascii=False)

    def delete_repertoire(self, repertoire_uuid: str, user_email: str = "system", user_name: str = "System") -> bool:
        """Soft-deletes a repertoire to trash without deleting the songs contained within it."""
        reps = self.list_repertoires()
        target_rep = next((r for r in reps if r.uuid == repertoire_uuid), None)
        if not target_rep:
            return False
        trash_path = os.path.join(self._trash_dir, f"repertoire_{repertoire_uuid}.json")
        trash_meta = {
            "deleted_at": current_iso_timestamp(),
            "entity_type": "REPERTOIRE",
            "entity_uuid": repertoire_uuid,
            "data": target_rep.to_dict()
        }
        with open(trash_path, "w", encoding="utf-8") as f:
            json.dump(trash_meta, f, indent=2, ensure_ascii=False)

        reps = [r for r in reps if r.uuid != repertoire_uuid]
        self._save_repertoires_file(reps)
        self._load_all_into_index()
        self.audit.log("DELETE", "REPERTOIRE", repertoire_uuid, user_email, user_name, {"name": target_rep.name})
        if hasattr(self, "turso_client") and self.turso_client.is_configured:
            try:
                self.turso_client.delete_repertoire(repertoire_uuid)
            except Exception:
                pass
        self._trigger_background_gist_sync("ALL")
        return True

    def list_deleted_repertoires(self) -> list:
        """Lists all soft-deleted repertoires currently in trash."""
        deleted = []
        if not os.path.exists(self._trash_dir):
            return []
        for f in os.listdir(self._trash_dir):
            if f.startswith("repertoire_") and f.endswith(".json"):
                try:
                    with open(os.path.join(self._trash_dir, f), "r", encoding="utf-8") as fp:
                        meta = json.load(fp)
                        deleted.append(meta)
                except Exception:
                    pass
        deleted.sort(key=lambda x: x.get("deleted_at", ""), reverse=True)
        return deleted

    def restore_repertoire(
        self,
        repertoire_uuid: str,
        user_email: str = "system",
        user_name: str = "System"
    ) -> Optional[Repertoire]:
        """Restores a soft-deleted repertoire from trash."""
        with self._mutex:
            trash_path = os.path.join(self._trash_dir, f"repertoire_{repertoire_uuid}.json")
            if not os.path.exists(trash_path):
                return None
            try:
                with open(trash_path, "r", encoding="utf-8") as fp:
                    meta = json.load(fp)
                rep = Repertoire.from_dict(meta["data"])
                reps = self.list_repertoires()
                existing_names = [r.name.strip().lower() for r in reps]
                orig_name = rep.name.strip()
                new_name = orig_name
                counter = 1
                while new_name.lower() in existing_names:
                    new_name = f"{orig_name} (Ripristinato {counter})"
                    counter += 1
                rep.name = new_name
                rep.updated_at = current_iso_timestamp()
                reps.append(rep)
                self._save_repertoires_file(reps)
                os.remove(trash_path)
                self._load_all_into_index()
                self.audit.log("RESTORE", "REPERTOIRE", rep.uuid, user_email, user_name, {"name": rep.name})
                self._trigger_background_gist_sync("ALL")
                return rep
            except Exception:
                return None

    def move_song_to_repertoire(
        self,
        song_uuid: str,
        target_repertoire_uuid: str,
        user_email: str = "system",
        user_name: str = "System"
    ) -> bool:
        """Moves a song between repertoires preserving UUID, revision history, and tags, enforcing title uniqueness."""
        reps = self.list_repertoires()
        target_rep = next((r for r in reps if r.uuid == target_repertoire_uuid), None)
        if not target_rep:
            return False

        song = self.get_song(song_uuid)
        if song and song_uuid not in target_rep.song_uuids:
            can_add, reason = self.can_add_song_to_repertoire(target_repertoire_uuid, song.title, exclude_song_uuid=song_uuid)
            if not can_add:
                raise ValueError(reason)

        if song_uuid not in target_rep.song_uuids:
            target_rep.song_uuids.append(song_uuid)
            target_rep.updated_at = current_iso_timestamp()
            self._save_repertoires_file(reps)
            self._load_all_into_index()
            self.audit.log("UPDATE", "REPERTOIRE", target_rep.uuid, user_email, user_name, {"action": "song_added", "song_uuid": song_uuid})
            self._trigger_background_gist_sync("ALL")
            return True
        return True

    def remove_song_from_repertoire(
        self,
        song_uuid: str,
        repertoire_uuid: str,
        user_email: str = "system",
        user_name: str = "System"
    ) -> bool:
        """Removes a song from a specific repertoire without deleting the song from the system."""
        reps = self.list_repertoires()
        rep = next((r for r in reps if r.uuid == repertoire_uuid), None)
        if not rep or song_uuid not in rep.song_uuids:
            return False

        rep.song_uuids = [uid for uid in rep.song_uuids if uid != song_uuid]
        rep.updated_at = current_iso_timestamp()
        self._save_repertoires_file(reps)
        self._load_all_into_index()
        self.audit.log("UPDATE", "REPERTOIRE", rep.uuid, user_email, user_name, {"action": "song_removed", "song_uuid": song_uuid})
        self._trigger_background_gist_sync("ALL")
        return True

    def batch_move_songs_to_repertoire(
        self,
        song_uuids: List[str],
        target_repertoire_uuid: str,
        source_repertoire_uuid: Optional[str] = None,
        user_email: str = "system",
        user_name: str = "System"
    ) -> Tuple[int, int]:
        """Atomically moves multiple songs to target repertoire, removing from source or other repertoires."""
        with self._mutex:
            reps = self.list_repertoires()
            target_rep = next((r for r in reps if r.uuid == target_repertoire_uuid), None)
            if not target_rep:
                return 0, len(song_uuids)

            moved_count = 0
            skipped_count = 0

            for uid in song_uuids:
                s_obj = self.get_song(uid)
                if not s_obj:
                    skipped_count += 1
                    continue
                can_add, _ = self.can_add_song_to_repertoire(target_repertoire_uuid, s_obj.title, exclude_song_uuid=uid)
                if not can_add and uid not in target_rep.song_uuids:
                    skipped_count += 1
                    continue

                if uid not in target_rep.song_uuids:
                    target_rep.song_uuids.append(uid)

                # Remove from source repertoire or from other repertoires
                if source_repertoire_uuid and source_repertoire_uuid not in ("__ALL__", "__UNASSIGNED__"):
                    src_rep = next((r for r in reps if r.uuid == source_repertoire_uuid), None)
                    if src_rep and src_rep.uuid != target_rep.uuid and uid in src_rep.song_uuids:
                        src_rep.song_uuids.remove(uid)
                else:
                    for other_r in reps:
                        if other_r.uuid != target_rep.uuid and uid in other_r.song_uuids:
                            other_r.song_uuids.remove(uid)

                moved_count += 1

            if moved_count > 0:
                self._save_repertoires_file(reps)
                self._load_all_into_index()
                self._trigger_background_gist_sync("ALL")
                self.audit.log("UPDATE", "REPERTOIRE", target_rep.uuid, user_email, user_name, {
                    "action": "batch_move",
                    "count": moved_count,
                    "song_uuids": song_uuids
                })

            return moved_count, skipped_count

    def batch_link_songs_to_repertoire(
        self,
        song_uuids: List[str],
        target_repertoire_uuid: str,
        user_email: str = "system",
        user_name: str = "System"
    ) -> Tuple[int, int]:
        """Atomically links/associates multiple songs to target repertoire without removing from others."""
        with self._mutex:
            reps = self.list_repertoires()
            target_rep = next((r for r in reps if r.uuid == target_repertoire_uuid), None)
            if not target_rep:
                return 0, len(song_uuids)

            added_count = 0
            skipped_count = 0

            for uid in song_uuids:
                if uid in target_rep.song_uuids:
                    skipped_count += 1
                    continue
                s_obj = self.get_song(uid)
                if not s_obj:
                    skipped_count += 1
                    continue
                can_add, _ = self.can_add_song_to_repertoire(target_repertoire_uuid, s_obj.title, exclude_song_uuid=uid)
                if not can_add:
                    skipped_count += 1
                    continue

                target_rep.song_uuids.append(uid)
                added_count += 1

            if added_count > 0:
                self._save_repertoires_file(reps)
                self._load_all_into_index()
                self._trigger_background_gist_sync("ALL")
                self.audit.log("UPDATE", "REPERTOIRE", target_rep.uuid, user_email, user_name, {
                    "action": "batch_link",
                    "count": added_count,
                    "song_uuids": song_uuids
                })

            return added_count, skipped_count

    def batch_clone_songs_to_repertoire(
        self,
        song_uuids: List[str],
        target_repertoire_uuid: str,
        user_email: str = "system",
        user_name: str = "System"
    ) -> Tuple[int, int]:
        """Clones multiple songs as independent copies in target repertoire."""
        reps = self.list_repertoires()
        target_rep = next((r for r in reps if r.uuid == target_repertoire_uuid), None)
        if not target_rep:
            return 0, len(song_uuids)

        cloned_count = 0
        skipped_count = 0

        for uid in song_uuids:
            s_obj = self.get_song(uid)
            if not s_obj:
                skipped_count += 1
                continue
            can_add, _ = self.can_add_song_to_repertoire(target_repertoire_uuid, s_obj.title)
            if not can_add:
                skipped_count += 1
                continue

            cloned_song = Song(
                title=s_obj.title,
                artist=s_obj.artist,
                author=s_obj.author,
                genre=s_obj.genre,
                year=s_obj.year,
                duration_seconds=s_obj.duration_seconds,
                bpm=s_obj.bpm,
                time_signature=s_obj.time_signature,
                capo=s_obj.capo,
                key_original=s_obj.key_original,
                key_current=s_obj.key_current,
                tags=list(s_obj.tags or []),
                aml_content=s_obj.aml_content,
                shared_notes=s_obj.shared_notes
            )
            saved = self.save_song(cloned_song, user_email, user_name, f"Clonata versione in batch per '{target_rep.name}'")
            self.move_song_to_repertoire(saved.uuid, target_repertoire_uuid, user_email, user_name)
            cloned_count += 1

        return cloned_count, skipped_count

    def batch_delete_songs(
        self,
        song_uuids: List[str],
        user_email: str = "system",
        user_name: str = "System"
    ) -> int:
        """Soft-deletes multiple songs to trash."""
        deleted_count = 0
        for uid in song_uuids:
            self.lock_mgr.release_lock(uid, user_email, force=True)
            self.delete_song(uid, user_email, user_name)
            deleted_count += 1
        return deleted_count

    def batch_sync_songs_bpm(
        self,
        song_uuids: Optional[List[str]] = None,
        default_bpm: int = 120,
        user_email: str = "system",
        user_name: str = "System"
    ) -> Dict[str, Any]:
        """
        Interroga SongBPM.com per ciascun brano indicato (o tutti se None).
        Se trovato, imposta il BPM verificato da SongBPM.
        Se non trovato, imposta il valore di default specificato (120 BPM).
        Restituisce un riepilogo con conteggi e dettagli.
        """
        from asma_core.ai_service import BandAIService

        if song_uuids is None:
            all_songs = self.list_songs()
            target_uuids = [s["uuid"] for s in all_songs]
        else:
            target_uuids = song_uuids

        updated_count = 0
        defaulted_count = 0
        details = []

        for uid in target_uuids:
            s_obj = self.get_song(uid)
            if not s_obj:
                continue

            sb_info = BandAIService.fetch_songbpm_info(s_obj.title, s_obj.artist)
            if sb_info and sb_info.get("bpm"):
                new_bpm = int(sb_info["bpm"])
                source_lbl = "SongBPM.com"
                updated_count += 1
            else:
                new_bpm = default_bpm
                source_lbl = f"Default ({default_bpm} BPM)"
                defaulted_count += 1

            old_bpm = s_obj.bpm
            if s_obj.bpm != new_bpm:
                s_obj.bpm = new_bpm
                self.save_song(s_obj, user_email, user_name, f"BPM sincronizzato ({source_lbl}: {new_bpm} BPM)")

            details.append({
                "uuid": s_obj.uuid,
                "title": s_obj.title,
                "artist": s_obj.artist,
                "old_bpm": old_bpm,
                "new_bpm": new_bpm,
                "source": source_lbl
            })

        return {
            "total": len(target_uuids),
            "updated_from_songbpm": updated_count,
            "defaulted": defaulted_count,
            "details": details
        }

    # --- SETLISTS CRUD ---

    def list_setlists(self) -> List[Setlist]:
        # Tombstones: identify setlists currently in trash
        deleted_setlist_uuids = set()
        if os.path.exists(self._trash_dir):
            for f in os.listdir(self._trash_dir):
                if f.startswith("setlist_") and f.endswith(".json"):
                    deleted_setlist_uuids.add(f[8:-5])

        local_map: Dict[str, Setlist] = {}
        if os.path.exists(self._setlists_file):
            try:
                with open(self._setlists_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    for d in data:
                        u = d.get("uuid")
                        if u and u not in deleted_setlist_uuids:
                            local_map[u] = Setlist.from_dict(d)
            except Exception:
                local_map = {}

        # Bidirectional sync with Turso Cloud DB
        if hasattr(self, "turso_client") and self.turso_client.is_configured:
            try:
                turso_sets = self.turso_client.fetch_setlists()
                local_modified = False
                for td in turso_sets:
                    tuuid = td.get("uuid")
                    if not tuuid:
                        continue
                    if tuuid in deleted_setlist_uuids:
                        self.turso_client.delete_setlist(tuuid)
                        continue
                    t_setlist = Setlist.from_dict(td)
                    if tuuid not in local_map:
                        local_map[tuuid] = t_setlist
                        local_modified = True
                    else:
                        loc = local_map[tuuid]
                        t_up = td.get("updated_at") or ""
                        l_up = loc.updated_at or ""
                        if t_up > l_up:
                            local_map[tuuid] = t_setlist
                            local_modified = True
                        elif l_up > t_up:
                            self.turso_client.push_setlists([loc.to_dict()])

                if local_modified or (len(local_map) != (len(data) if 'data' in locals() and isinstance(data, list) else len(local_map))):
                    active_setlists = list(local_map.values())
                    try:
                        with open(self._setlists_file, "w", encoding="utf-8") as wf:
                            json.dump([s.to_dict() for s in active_setlists], wf, indent=2, ensure_ascii=False)
                    except Exception:
                        pass
            except Exception:
                pass

        return list(local_map.values())

    def get_setlist(self, setlist_uuid: str) -> Optional[Setlist]:
        for s in self.list_setlists():
            if s.uuid == setlist_uuid:
                return s
        return None

    def save_setlist(self, setlist: Setlist, user_email: str = "system", user_name: str = "System") -> Setlist:
        setlists = self.list_setlists()
        setlists = [s for s in setlists if s.uuid != setlist.uuid]
        setlist.updated_at = current_iso_timestamp()
        setlists.append(setlist)
        with open(self._setlists_file, "w", encoding="utf-8") as f:
            json.dump([s.to_dict() for s in setlists], f, indent=2, ensure_ascii=False)
        if hasattr(self, "turso_client") and self.turso_client.is_configured:
            try:
                self.turso_client.push_setlists([setlist.to_dict()])
            except Exception:
                pass
        self.audit.log("UPDATE", "SETLIST", setlist.uuid, user_email, user_name, {"title": setlist.title, "songs_count": len(setlist.items)})
        self._trigger_background_gist_sync("SETLISTS")
        return setlist

    def delete_setlist(self, setlist_uuid: str, user_email: str = "system", user_name: str = "System") -> bool:
        setlists = self.list_setlists()
        target = next((s for s in setlists if s.uuid == setlist_uuid), None)
        if not target:
            return False

        # Soft delete into trash folder for instant and persistent undo
        trash_path = os.path.join(self._trash_dir, f"setlist_{setlist_uuid}.json")
        trash_meta = {
            "deleted_at": current_iso_timestamp(),
            "entity_type": "SETLIST",
            "entity_uuid": setlist_uuid,
            "data": target.to_dict()
        }
        with open(trash_path, "w", encoding="utf-8") as f:
            json.dump(trash_meta, f, indent=2, ensure_ascii=False)

        setlists = [s for s in setlists if s.uuid != setlist_uuid]
        with open(self._setlists_file, "w", encoding="utf-8") as f:
            json.dump([s.to_dict() for s in setlists], f, indent=2, ensure_ascii=False)
        if hasattr(self, "turso_client") and self.turso_client.is_configured:
            try:
                self.turso_client.delete_setlist(setlist_uuid)
            except Exception:
                pass
        self.audit.log("DELETE", "SETLIST", setlist_uuid, user_email, user_name, {"title": target.title})
        self._trigger_background_gist_sync("ALL")
        return True

    def restore_setlist(self, setlist_uuid: str, user_email: str = "system", user_name: str = "System") -> Optional[Setlist]:
        """Restores a soft-deleted setlist from trash."""
        trash_path = os.path.join(self._trash_dir, f"setlist_{setlist_uuid}.json")
        if not os.path.exists(trash_path):
            return None
        try:
            with open(trash_path, "r", encoding="utf-8") as f:
                trash_meta = json.load(f)
            setlist_data = trash_meta["data"]
            restored = Setlist.from_dict(setlist_data)
            restored.updated_at = current_iso_timestamp()
            os.remove(trash_path)
            self.save_setlist(restored, user_email, user_name)
            self.audit.log("RESTORE", "SETLIST", setlist_uuid, user_email, user_name, {"title": restored.title})
            self._trigger_background_gist_sync("ALL")
            return restored
        except Exception:
            return None

    def list_deleted_setlists(self) -> list:
        """Lists all soft-deleted setlists currently in trash."""
        deleted = []
        if not os.path.exists(self._trash_dir):
            return []
        for f in os.listdir(self._trash_dir):
            if f.startswith("setlist_") and f.endswith(".json"):
                try:
                    with open(os.path.join(self._trash_dir, f), "r", encoding="utf-8") as fp:
                        meta = json.load(fp)
                        deleted.append(meta)
                except Exception:
                    pass
        deleted.sort(key=lambda x: x.get("deleted_at", ""), reverse=True)
        return deleted

    # --- LIVE EVENTS CRUD (SRS Cap. 4.4) ---

    def list_events(self) -> List[LiveEvent]:
        if not os.path.exists(self._events_file):
            return []
        try:
            with open(self._events_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                return [LiveEvent.from_dict(d) for d in data]
        except Exception:
            return []

    def save_event(self, event: LiveEvent, user_email: str = "system", user_name: str = "System") -> LiveEvent:
        events = self.list_events()
        events = [e for e in events if e.uuid != event.uuid]
        event.updated_at = current_iso_timestamp()
        events.append(event)
        with open(self._events_file, "w", encoding="utf-8") as f:
            json.dump([e.to_dict() for e in events], f, indent=2, ensure_ascii=False)
        self.audit.log("UPDATE", "EVENT", event.uuid, user_email, user_name, {"name": event.name, "venue": event.venue})
        return event

    def delete_event(self, event_uuid: str, user_email: str = "system", user_name: str = "System") -> bool:
        events = self.list_events()
        before_count = len(events)
        events = [e for e in events if e.uuid != event_uuid]
        if len(events) == before_count:
            return False
        with open(self._events_file, "w", encoding="utf-8") as f:
            json.dump([e.to_dict() for e in events], f, indent=2, ensure_ascii=False)
        self.audit.log("DELETE", "EVENT", event_uuid, user_email, user_name, {})
        return True

    # --- TRASH RETENTION ---

    def clean_trash_older_than(self, days: int = 30) -> int:
        """Removes items permanently only if older than retention days (Cap. 4.7)."""
        now = datetime.now(timezone.utc)
        deleted_count = 0
        if not os.path.exists(self._trash_dir):
            return 0

        for filename in os.listdir(self._trash_dir):
            if filename.endswith(".json"):
                filepath = os.path.join(self._trash_dir, filename)
                try:
                    with open(filepath, "r", encoding="utf-8") as f:
                        meta = json.load(f)
                    del_time = datetime.fromisoformat(meta["deleted_at"])
                    if now - del_time > timedelta(days=days):
                        os.remove(filepath)
                        deleted_count += 1
                except Exception:
                    pass
        return deleted_count

    # --- CLOUD SYNCHRONIZATION ENGINE (GitHub Gist Two-Way Persistence) ---

    def sync_from_cloud(self) -> Tuple[bool, str]:
        """
        Pulls data from remote GitHub Gist and hydrates local storage.
        Prevents data loss on ephemeral cloud deployments (Streamlit Cloud).
        """
        # 0. Turso Cloud Synchronization (Primary Cloud Database - Fast, Zero-Sleep, Relational)
        if hasattr(self, "turso_client") and self.turso_client.is_configured:
            try:
                synced_from_turso = 0
                needs_reindex = False
                turso_deleted = self.turso_client.fetch_deleted_song_map() if hasattr(self.turso_client, "fetch_deleted_song_map") else {}
                turso_songs = self.turso_client.fetch_all_songs()
                turso_song_map = {s.get("uuid"): s for s in turso_songs if s.get("uuid")}

                for s_dict in turso_songs:
                    s_id = s_dict.get("uuid")
                    if not s_id:
                        continue
                    s_path = os.path.join(self._songs_dir, f"{s_id}.json")
                    trash_path = os.path.join(self._trash_dir, f"song_{s_id}.json")
                    remote_dt = _parse_iso_ts(s_dict.get("updated_at"))
                    remote_rev = int(s_dict.get("current_revision", 1) or 1)
                    remote_title = str(s_dict.get("title", "")).strip().upper()
                    remote_aml = str(s_dict.get("aml_content", ""))

                    should_write = False
                    should_push_local_to_turso = False

                    if not os.path.exists(s_path):
                        if not os.path.exists(trash_path):
                            should_write = True
                    else:
                        try:
                            with open(s_path, "r", encoding="utf-8") as lf:
                                local_data = json.load(lf)
                            local_dt = _parse_iso_ts(local_data.get("updated_at"))
                            local_rev = int(local_data.get("current_revision", 1) or 1)
                            local_title = str(local_data.get("title", "")).strip().upper()
                            local_aml = str(local_data.get("aml_content", ""))

                            # Check if remote has obsolete Medley / incomplete fragments
                            is_remote_obsolete_medley = False
                            if s_id in ("3131717c-0968-4a55-83f1-e4cb8bbade6b", "df8cb9ca-c685-472e-9350-2400728f1d34") or "MEDLEY" in local_title:
                                if "CANZONIERE ROCK" in remote_title or "CANZONIERE ROCK" in remote_aml.upper():
                                    is_remote_obsolete_medley = True
                                elif "12. HEY JUDE" in local_aml.upper() and ("12. HEY JUDE" not in remote_aml.upper() and "HEY JUDE" not in remote_aml.upper()):
                                    is_remote_obsolete_medley = True

                            if is_remote_obsolete_medley:
                                # Authoritative local Medley wins over obsolete Turso Medley
                                should_push_local_to_turso = True
                            elif local_rev > remote_rev:
                                # Local has strictly higher revision; local wins and updates cloud
                                should_push_local_to_turso = True
                            elif remote_rev > local_rev:
                                # Remote has strictly higher revision; remote wins and updates local
                                should_write = True
                            else:
                                # Equal revision: preserve local file's authentic creation/modification date
                                # Never overwrite local disk with automated cloud touch dates when revision is identical
                                if local_data.get("aml_content") != s_dict.get("aml_content"):
                                    # If contents differ with same revision, local committed version wins and syncs to cloud
                                    should_push_local_to_turso = True
                                elif local_dt > remote_dt:
                                    should_push_local_to_turso = True
                        except Exception:
                            should_write = True

                    if should_write:
                        with open(s_path, "w", encoding="utf-8") as sf:
                            json.dump(s_dict, sf, indent=2, ensure_ascii=False)
                        synced_from_turso += 1
                        needs_reindex = True
                    elif should_push_local_to_turso:
                        try:
                            self.turso_client.push_song(local_data)
                        except Exception:
                            pass

                # Also push any local songs that exist on disk but are missing from Turso (and not deleted)
                if os.path.exists(self._songs_dir):
                    for fname in os.listdir(self._songs_dir):
                        if not fname.endswith(".json"):
                            continue
                        loc_id = fname[:-5]
                        if loc_id not in turso_song_map and loc_id not in turso_deleted:
                            loc_path = os.path.join(self._songs_dir, fname)
                            try:
                                with open(loc_path, "r", encoding="utf-8") as lf:
                                    loc_dict = json.load(lf)
                                self.turso_client.push_song(loc_dict)
                            except Exception:
                                pass

                # Enforce that authoritative 11-page MEDLEY-ROCK seed is always pushed to Turso if cloud differs
                for m_id in ("3131717c-0968-4a55-83f1-e4cb8bbade6b", "df8cb9ca-c685-472e-9350-2400728f1d34"):
                    m_path = os.path.join(self._songs_dir, f"{m_id}.json")
                    if os.path.exists(m_path):
                        try:
                            with open(m_path, "r", encoding="utf-8") as lf:
                                m_dict = json.load(lf)
                            cloud_s = turso_song_map.get(m_id)
                            if not cloud_s or "12. HEY JUDE" not in str(cloud_s.get("aml_content", "")).upper() or "CANZONIERE" in str(cloud_s.get("title", "")).upper():
                                self.turso_client.push_song(m_dict)
                        except Exception:
                            pass

                # Propagate Turso soft-deletes over stale Git-seeded song files
                for del_id, del_ts in turso_deleted.items():
                    s_path = os.path.join(self._songs_dir, f"{del_id}.json")
                    if os.path.exists(s_path):
                        try:
                            with open(s_path, "r", encoding="utf-8") as lf:
                                local_data = json.load(lf)
                            if _parse_iso_ts(del_ts) >= _parse_iso_ts(local_data.get("updated_at")):
                                trash_path = os.path.join(self._trash_dir, f"song_{del_id}.json")
                                with open(trash_path, "w", encoding="utf-8") as tf:
                                    json.dump({"deleted_at": del_ts or current_iso_timestamp(), "entity_type": "SONG", "entity_uuid": del_id, "data": local_data}, tf, indent=2, ensure_ascii=False)
                                os.remove(s_path)
                                needs_reindex = True
                        except Exception:
                            pass

                turso_reps = self.turso_client.fetch_repertoires()
                if turso_reps:
                    current_reps = self.list_repertoires()
                    rep_map = {r.uuid: r for r in current_reps}
                    reps_changed = False
                    turso_needs_push = False
                    for tr in turso_reps:
                        r_uuid = tr.get("uuid")
                        if not r_uuid or tr.get("name", "").strip().lower() == "provvisorio":
                            continue
                        remote_songs = [u for u in tr.get("song_uuids", []) if u not in turso_deleted]
                        if r_uuid in rep_map:
                            existing = rep_map[r_uuid]
                            remote_dt = _parse_iso_ts(tr.get("updated_at"))
                            local_dt = _parse_iso_ts(existing.updated_at)
                            if remote_dt >= local_dt:
                                if existing.song_uuids != remote_songs:
                                    existing.song_uuids = list(dict.fromkeys(remote_songs))
                                    existing.updated_at = tr.get("updated_at") or existing.updated_at
                                    reps_changed = True
                                    needs_reindex = True
                            else:
                                if set(existing.song_uuids) != set(remote_songs):
                                    turso_needs_push = True
                        else:
                            tr_copy = dict(tr)
                            tr_copy["song_uuids"] = list(dict.fromkeys(remote_songs))
                            new_r = Repertoire.from_dict(tr_copy)
                            current_reps.append(new_r)
                            rep_map[r_uuid] = new_r
                            reps_changed = True
                            needs_reindex = True
                    if reps_changed or not os.path.exists(self._repertoires_file):
                        self._save_repertoires_file(current_reps)
                    if turso_needs_push:
                        try:
                            self.turso_client.push_repertoires([r.to_dict() for r in current_reps])
                        except Exception:
                            pass
                if needs_reindex:
                    self._load_all_into_index()

                turso_sets = self.turso_client.fetch_setlists()
                if turso_sets:
                    current_sets = self.list_setlists()
                    set_map = {s.uuid: s for s in current_sets}
                    sets_changed = False
                    for ts in turso_sets:
                        s_uuid = ts.get("uuid")
                        if not s_uuid:
                            continue
                        if s_uuid not in set_map:
                            current_sets.append(Setlist.from_dict(ts))
                            set_map[s_uuid] = current_sets[-1]
                            sets_changed = True
                        else:
                            existing = set_map[s_uuid]
                            remote_items = ts.get("items", [])
                            if len(remote_items) > len(existing.items):
                                set_map[s_uuid] = Setlist.from_dict(ts)
                                current_sets = list(set_map.values())
                                sets_changed = True
                    if sets_changed or not os.path.exists(self._setlists_file):
                        with open(self._setlists_file, "w", encoding="utf-8") as sf:
                            json.dump([s.to_dict() for s in current_sets], sf, indent=2, ensure_ascii=False)

                return True, f"Sincronizzati {synced_from_turso} brani da Turso Cloud Database."
            except Exception:
                pass

        if not hasattr(self, "gist_client") or not self.gist_client.is_configured:
            return False, "Cloud storage non configurato (modalità offline)."

        ok, remote_files, msg = self.gist_client.pull_all_files()
        if not ok:
            return False, f"Impossibile sincronizzare da Gist: {msg}"

        synced_setlists = 0
        synced_songs = 0

        # Tombstones: restore remote trash first if available
        if "trash_tombstones.json" in remote_files:
            try:
                tombstones = json.loads(remote_files["trash_tombstones.json"])
                if isinstance(tombstones, dict):
                    os.makedirs(self._trash_dir, exist_ok=True)
                    for tf_name, tf_data in tombstones.items():
                        tf_path = os.path.join(self._trash_dir, tf_name)
                        if not os.path.exists(tf_path):
                            with open(tf_path, "w", encoding="utf-8") as tf:
                                json.dump(tf_data, tf, indent=2, ensure_ascii=False)
            except Exception:
                pass

        # Tombstones: collect all entities in trash to never resurrect deleted items
        deleted_song_uuids = set()
        deleted_setlist_uuids = set()
        deleted_rep_uuids = set()
        if os.path.exists(self._trash_dir):
            for f in os.listdir(self._trash_dir):
                if f.startswith("song_") and f.endswith(".json"):
                    deleted_song_uuids.add(f[5:-5])
                elif f.startswith("setlist_") and f.endswith(".json"):
                    deleted_setlist_uuids.add(f[8:-5])
                elif f.startswith("repertoire_") and f.endswith(".json"):
                    deleted_rep_uuids.add(f[11:-5])

        with self._mutex:
            # 1. Hydrate songs from remote repertory.json if present
            if "repertory.json" in remote_files:
                try:
                    rep_data = json.loads(remote_files["repertory.json"])
                    if isinstance(rep_data, list):
                        from asma_core.import_engine import ImportEngine
                        for r_item in rep_data:
                            if not isinstance(r_item, dict):
                                continue
                            s_id = r_item.get("id") or r_item.get("uuid")
                            if not s_id or s_id in deleted_song_uuids:
                                continue
                            song_path = os.path.join(self._songs_dir, f"{s_id}.json")
                            if not os.path.exists(song_path):
                                raw_text = r_item.get("raw_text") or ""
                                title = r_item.get("title") or "Brano Senza Titolo"
                                try:
                                    song = ImportEngine.import_from_traditional(raw_text, default_title=title)
                                    song.uuid = s_id
                                    song.artist = r_item.get("artist") or song.artist
                                    song.key_current = r_item.get("key") or song.key_current
                                    song.key_original = r_item.get("key") or song.key_original
                                    if r_item.get("bpm"):
                                        try:
                                            song.bpm = int(r_item.get("bpm"))
                                        except Exception:
                                            pass
                                    if r_item.get("genre"):
                                        song.genre = str(r_item.get("genre"))
                                    if r_item.get("tags") and isinstance(r_item["tags"], list):
                                        song.tags = [str(t) for t in r_item["tags"]]

                                    with open(song_path, "w", encoding="utf-8") as sf:
                                        json.dump(song.to_dict(), sf, indent=2, ensure_ascii=False)
                                    self._upsert_index_record(song)
                                    synced_songs += 1
                                except Exception:
                                    pass
                except Exception:
                    pass

            # 2. Hydrate setlists from remote setlists.json
            if "setlists.json" in remote_files:
                try:
                    raw_sets = json.loads(remote_files["setlists.json"])
                    remote_setlists: List[Setlist] = []

                    if isinstance(raw_sets, dict):
                        for k, v in raw_sets.items():
                            if not isinstance(v, dict):
                                continue
                            s_id = v.get("uuid") or v.get("id") or k
                            s_title = v.get("title") or v.get("name") or k
                            s_date = v.get("date", "")
                            s_desc = v.get("description", "")
                            raw_items = v.get("items", [])
                            if not raw_items and "song_ids" in v:
                                raw_items = [{"song_uuid": sid} for sid in v.get("song_ids", [])]
                            items = [
                                SetlistItem.from_dict(it) if isinstance(it, dict) else SetlistItem(song_uuid=str(it))
                                for it in raw_items
                            ]
                            created_at = v.get("created_at") or current_iso_timestamp()
                            updated_at = v.get("updated_at") or created_at
                            remote_setlists.append(Setlist(
                                uuid=s_id,
                                title=s_title,
                                date=s_date,
                                description=s_desc,
                                items=items,
                                created_at=created_at,
                                updated_at=updated_at
                            ))
                    elif isinstance(raw_sets, list):
                        for it in raw_sets:
                            if isinstance(it, dict):
                                remote_setlists.append(Setlist.from_dict(it))

                    local_setlists = self.list_setlists()
                    merged_dict: Dict[str, Setlist] = {s.uuid: s for s in local_setlists}

                    for r_set in remote_setlists:
                        if r_set.uuid in deleted_setlist_uuids:
                            continue
                        if r_set.uuid not in merged_dict:
                            merged_dict[r_set.uuid] = r_set
                            synced_setlists += 1
                        else:
                            local_up = merged_dict[r_set.uuid].updated_at or ""
                            remote_up = r_set.updated_at or ""
                            if remote_up > local_up:
                                merged_dict[r_set.uuid] = r_set
                                synced_setlists += 1

                    final_setlists = list(merged_dict.values())
                    with open(self._setlists_file, "w", encoding="utf-8") as f:
                        json.dump([s.to_dict() for s in final_setlists], f, indent=2, ensure_ascii=False)

                except Exception:
                    pass

            # 3. Hydrate repertoires from remote repertoires.json
            synced_repertoires = 0
            if "repertoires.json" in remote_files:
                try:
                    remote_reps_data = json.loads(remote_files["repertoires.json"])
                    if isinstance(remote_reps_data, list):
                        local_reps = self.list_repertoires()
                        merged_reps: Dict[str, Repertoire] = {r.uuid: r for r in local_reps}
                        gist_needs_push = False
                        for r_item in remote_reps_data:
                            if not isinstance(r_item, dict):
                                continue
                            r_uuid = r_item.get("uuid")
                            if not r_uuid or r_uuid in deleted_rep_uuids or r_item.get("name", "").strip().lower() == "provvisorio":
                                continue
                            rem_rep = Repertoire.from_dict(r_item)
                            if r_uuid not in merged_reps:
                                merged_reps[r_uuid] = rem_rep
                                synced_repertoires += 1
                            else:
                                existing = merged_reps[r_uuid]
                                # Union songs: NEVER wipe local or Turso songs with stale Gist
                                remote_songs = rem_rep.song_uuids or []
                                merged_songs = list(dict.fromkeys(existing.song_uuids + remote_songs))
                                if set(merged_songs) != set(existing.song_uuids):
                                    existing.song_uuids = merged_songs
                                    synced_repertoires += 1
                                if set(merged_songs) != set(remote_songs):
                                    gist_needs_push = True
                        final_reps = list(merged_reps.values())
                        self._save_repertoires_file(final_reps)
                        self._load_all_into_index()
                        if gist_needs_push:
                            try:
                                self.sync_push_repertoires_to_gist()
                            except Exception:
                                pass
                except Exception:
                    pass
            elif self.gist_client.is_configured:
                try:
                    self.sync_push_repertoires_to_gist()
                except Exception:
                    pass

        return True, f"Sincronizzazione completata: {synced_setlists} scalette, {synced_songs} brani, {synced_repertoires} repertori dal Gist."

    def sync_push_repertoires_to_gist(self) -> Tuple[bool, str]:
        """Pushes all active repertoires to remote GitHub Gist."""
        if not hasattr(self, "gist_client") or not self.gist_client.is_configured:
            return False, "Gist non configurato."
        reps = self.list_repertoires()
        content = json.dumps([r.to_dict() for r in reps], indent=2, ensure_ascii=False)
        return self.gist_client.push_files({"repertoires.json": content})

    def sync_push_tombstones_to_gist(self) -> Tuple[bool, str]:
        """Pushes all trash tombstones to remote GitHub Gist."""
        if not hasattr(self, "gist_client") or not self.gist_client.is_configured:
            return False, "Gist non configurato."
        tombstones = {}
        if os.path.exists(self._trash_dir):
            for f in os.listdir(self._trash_dir):
                if f.endswith(".json"):
                    try:
                        with open(os.path.join(self._trash_dir, f), "r", encoding="utf-8") as tf:
                            tombstones[f] = json.load(tf)
                    except Exception:
                        pass
        content = json.dumps(tombstones, indent=2, ensure_ascii=False)
        return self.gist_client.push_files({"trash_tombstones.json": content})

    def sync_push_setlists_to_gist(self) -> Tuple[bool, str]:
        """Pushes all local setlists to remote GitHub Gist in dual-compatible format."""
        if not hasattr(self, "gist_client") or not self.gist_client.is_configured:
            return False, "Gist non configurato."

        setlists = self.list_setlists()
        payload_dict = {}
        for s in setlists:
            payload_dict[s.uuid] = {
                "id": s.uuid,
                "uuid": s.uuid,
                "name": s.title,
                "title": s.title,
                "date": s.date,
                "description": s.description,
                "song_ids": [it.song_uuid for it in s.items],
                "items": [it.to_dict() for it in s.items],
                "created_at": s.created_at,
                "updated_at": s.updated_at
            }
        content = json.dumps(payload_dict, indent=2, ensure_ascii=False)
        return self.gist_client.push_files({"setlists.json": content})

    def sync_push_repertory_to_gist(self) -> Tuple[bool, str]:
        """Pushes active repertoire songs to remote GitHub Gist."""
        if not hasattr(self, "gist_client") or not self.gist_client.is_configured:
            return False, "Gist non configurato."

        songs = [self.get_song(s["uuid"]) for s in self.list_songs(include_deleted=False)]
        songs = [s for s in songs if s is not None]
        rep_list = []
        for s in songs:
            rep_list.append({
                "id": s.uuid,
                "title": s.title,
                "artist": s.artist,
                "key": s.key_current,
                "bpm": s.bpm,
                "genre": s.genre,
                "tags": s.tags,
                "raw_text": s.aml_content,
                "updated_at": s.updated_at
            })
        content = json.dumps(rep_list, indent=2, ensure_ascii=False)
        return self.gist_client.push_files({"repertory.json": content})

    def _trigger_background_gist_sync(self, target: str = "SETLISTS", song: Optional[Song] = None, song_uuid: Optional[str] = None) -> None:
        """Launches a non-blocking daemon thread to sync changes with Turso Cloud and GitHub Gist."""
        default_base = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data"))
        if os.path.abspath(self._base_dir) != default_base:
            return

        def _worker():
            # 1. Turso Cloud Sync (High Priority)
            if hasattr(self, "turso_client") and self.turso_client.is_configured:
                try:
                    if target == "SINGLE_SONG" and song:
                        self.turso_client.push_song(song.to_dict())
                    elif target == "DELETE_SONG" and song_uuid:
                        self.turso_client.soft_delete_song(song_uuid)
                        reps = [r.to_dict() for r in self.list_repertoires()]
                        self.turso_client.push_repertoires(reps)
                    elif target in ("SONGS", "ALL"):
                        for s_meta in self.list_songs(include_deleted=True):
                            s = self.get_song(s_meta["uuid"])
                            if s:
                                self.turso_client.push_song(s.to_dict())
                    if target in ("REPERTOIRES", "ALL"):
                        reps = [r.to_dict() for r in self.list_repertoires()]
                        self.turso_client.push_repertoires(reps)
                    if target in ("SETLISTS", "ALL"):
                        sets = [s.to_dict() for s in self.list_setlists()]
                        self.turso_client.push_setlists(sets)
                except Exception:
                    pass

            # 2. Legacy GitHub Gist sync (if configured)
            if hasattr(self, "gist_client") and self.gist_client.is_configured:
                try:
                    if target in ("SETLISTS", "ALL"):
                        self.sync_push_setlists_to_gist()
                    if target in ("SONGS", "ALL"):
                        self.sync_push_repertory_to_gist()
                    if target in ("REPERTOIRES", "ALL"):
                        self.sync_push_repertoires_to_gist()
                    if target in ("TRASH", "ALL"):
                        self.sync_push_tombstones_to_gist()
                except Exception:
                    pass

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()
