# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
import asyncio
import copy
import re
import unicodedata
from typing import Any, cast

import httpx

from src.console import logger
from src.meta import Meta
from src.slot_rules.profile import (
    DV,
    HDR10,
    HDR10P,
    HLG,
    PQ10,
    SD,
    WEBDL,
    WEBRIP,
    _traits_from_mediainfo_text,
    codec_from_text,
    editions_from_text,
    hdr_from_meta_value,
    hdr_from_name,
    kind_from_meta,
    kind_from_name,
    kind_from_type_label,
    normalize_resolution,
    resolution_from_name,
)
from src.trackers.naming import add_incomplete_pack_marker
from src.trackers.UNIT3D import UNIT3D
from src.trump_reports import TrumpPlan, TrumpSupport


class VietMediaF(UNIT3D):
    """VietMediaF's UNIT3D API adapter."""

    tracker = "VIETMEDIAF"
    display_name = "VietMediaF"
    base_url = "https://tracker.vietmediaf.store"
    banned_groups: tuple[str, ...] = ()
    bad_release_groups: tuple[str, ...] = ("YIFY", "YTS", "mSD", "MeGusta", "3cTWeB", "FGT")
    id_url = f"{base_url}/api/torrents/"
    upload_url = f"{base_url}/api/torrents/upload"
    requests_url = f"{base_url}/api/requests/filter"
    search_url = f"{base_url}/api/torrents/filter"
    trumping_url = f"{base_url}/api/trumping-reports/filter"
    trump_reports_url = f"{base_url}/api/trumping-reports"
    trump_support = TrumpSupport(searchable=True, comparison=False)
    torrent_url = f"{base_url}/torrents/"
    supported_categories = ("MOVIE", "TV")
    tracker_urls = (base_url,)
    allowed_bloated_audio_languages = ("vi", "tiếng việt", "tieng viet")
    # VietMediaF allows 6 retries for rate limits and transient connection issues
    search_max_retries: int = 6
    trump_report_max_retries: int = 6
    max_retries: int = 6

    _vmf_tag_pattern = re.compile(
        r"(?<![A-Za-z0-9])(?:ViE(?:[ .-]+(?P<dub>(?i:DUB)))?|(?P<casefolded_dub>(?i:VIE[ .-]+DUB)))(?![A-Za-z0-9])"
    )
    _resolution_pattern = re.compile(r"(?<![A-Za-z0-9])(?:8640p|4320p|2160p|1440p|1080[pi]|720p|576[pi]|480[pi]|8K|4K)(?![A-Za-z0-9])", re.IGNORECASE)
    _resolution_anchor_pattern = re.compile(r"(?<![A-Za-z0-9])(?:8640p|4320p|2160p|1440p|1080[pi]|720p|576[pi]|480[pi])(?![A-Za-z0-9])", re.IGNORECASE)
    _resolution_alias_anchor_pattern = re.compile(
        r"(?<![A-Za-z0-9])(?:8K|4K)(?=(?:[ .-]+(?P<modifier>HDR(?:10(?:\+|Plus)?)?|DV|DoVi|HLG|SDR|Dolby[ .-]?Vision))*"
        r"[ .-]+(?:UHD[ .-]?Blu[ .-]?Ray|Blu[ .-]?Ray|WEB[ .-]?(?:DL|Rip)|HDTV|DVD|REMUX)(?![A-Za-z0-9]))",
        re.IGNORECASE,
    )
    _source_pattern = re.compile(
        r"(?<![A-Za-z0-9])(?:UHD[ .-]?BluRay|Blu[ .-]?Ray|WEB(?:[ .-]?(?:DL|Rip))?|HDTV|DVD|REMUX)(?![A-Za-z0-9])",
        re.IGNORECASE,
    )
    _source_anchor_pattern = re.compile(
        r"(?<![A-Za-z0-9])(?:UHD[ .-]?Blu[ .-]?Ray|Blu[ .-]?Ray|WEB[ .-]?(?:DL|Rip)|HDTV|DVD|REMUX)(?![A-Za-z0-9])",
        re.IGNORECASE,
    )
    _dub_title_tokens = (re.compile(r"\blong\s+tieng\b"), re.compile(r"\b(?:uslt|vnlt)\b"))
    _voice_over_title_tokens = (re.compile(r"\bthuyet\s+minh\b"), re.compile(r"\btm\b"))
    _vietnamese_language_tokens = frozenset({"vi", "vie", "vietnamese"})
    _tv_release_pattern = re.compile(
        r"\b[sS]\d{1,2}(?:[eE]\d{1,3})*\b|\b(?:season|series|ep|episode)[.\s_-]*\d+\b|\b[eE]\d{2,3}\b",
        re.IGNORECASE,
    )

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config, tracker_name="VIETMEDIAF")

    @classmethod
    def _is_tv_release_name(cls, name: str) -> bool:
        return bool(cls._tv_release_pattern.search(name))

    @staticmethod
    def _normalized_words(value: str) -> str:
        normalized = unicodedata.normalize("NFKD", value.casefold()).replace("đ", "d")
        ascii_text = "".join(character for character in normalized if not unicodedata.combining(character))
        return re.sub(r"[^a-z0-9]+", " ", ascii_text).strip()

    @classmethod
    def _extract_audio_titles(cls, meta: Meta) -> list[str]:
        mediainfo = meta.mediainfo
        if not isinstance(mediainfo, dict):
            return []

        media = mediainfo.get("media")
        if not isinstance(media, dict):
            return []
        media = cast(dict[str, Any], media)

        raw_tracks = media.get("track", [])
        if not isinstance(raw_tracks, list):
            return []
        raw_tracks = cast(list[Any], raw_tracks)

        titles: list[str] = []
        for raw_track in raw_tracks:
            if not isinstance(raw_track, dict):
                continue
            track = cast(dict[str, Any], raw_track)
            if str(track.get("@type", "")).casefold() != "audio":
                continue
            for key, value in track.items():
                normalized_key = str(key).casefold()
                if (normalized_key == "title" or normalized_key.startswith("title_string")) and isinstance(value, str) and value.strip():
                    titles.append(value.strip())

        return list(dict.fromkeys(titles))

    @classmethod
    def _metadata_audio_tag(cls, meta: Meta) -> str | None:
        normalized_titles = [cls._normalized_words(title) for title in cls._extract_audio_titles(meta)]
        if any(pattern.search(title) for title in normalized_titles for pattern in cls._dub_title_tokens):
            return "dub"
        if any(pattern.search(title) for title in normalized_titles for pattern in cls._voice_over_title_tokens):
            return "vie"

        raw_languages = meta.audio_languages or []
        languages = [raw_languages] if isinstance(raw_languages, str) else raw_languages
        for language in languages:
            if not isinstance(language, str):
                continue
            normalized_language = cls._normalized_words(language)
            if cls._vietnamese_language_tokens.intersection(normalized_language.split()) or "tieng viet" in normalized_language:
                return "vie"
        return None

    @classmethod
    def _existing_audio_tag(cls, name: str) -> str | None:
        matches = list(cls._vmf_tag_pattern.finditer(name))
        if any(match.group("dub") or match.group("casefolded_dub") for match in matches):
            return "dub"
        if matches:
            return "vie"
        return None

    @classmethod
    def _remove_existing_audio_tags(cls, name: str) -> str:
        cleaned = name
        matches = list(cls._vmf_tag_pattern.finditer(name))
        wrapper_pairs = {"[": "]", "(": ")", "{": "}"}

        # Work right-to-left so each original match offset remains valid while
        # adjacent separators are collapsed into one canonical gap.
        for match in reversed(matches):
            tag_start = match.start()
            tag_end = match.end()

            while True:
                left_wrapper_match = re.search(r"(?P<wrapper>\[|\(|\{)\s*$", cleaned[:tag_start])
                right_wrapper_match = re.match(r"\s*(?P<wrapper>\]|\)|\})", cleaned[tag_end:])
                if not left_wrapper_match or not right_wrapper_match or wrapper_pairs[left_wrapper_match.group("wrapper")] != right_wrapper_match.group("wrapper"):
                    break
                tag_start = left_wrapper_match.start()
                tag_end += right_wrapper_match.end()

            left = cleaned[:tag_start]
            right = cleaned[tag_end:]
            left_separator_match = re.search(r"[\s.-]+$", left)
            right_separator_match = re.match(r"[\s.-]+", right)
            left_separator = left_separator_match.group() if left_separator_match else ""
            right_separator = right_separator_match.group() if right_separator_match else ""
            left_content = left[: len(left) - len(left_separator)] if left_separator else left
            right_content = right[len(right_separator) :]

            replacement = ""
            if left_content and right_content:
                technical_suffix = cls._resolution_pattern.match(right_content) or cls._source_pattern.match(right_content)
                if "-" in right_separator and technical_suffix is None:
                    # A non-technical suffix after a hyphen is the release group.
                    replacement = "-"
                elif "." in left_separator or "." in right_separator:
                    replacement = "."
                elif any(character.isspace() for character in left_separator + right_separator):
                    replacement = " "
                elif "-" in left_separator or "-" in right_separator:
                    replacement = "-"
                else:
                    replacement = "." if "." in name and " " not in name else " "

            start = tag_start - len(left_separator)
            end = tag_end + len(right_separator)
            cleaned = f"{cleaned[:start]}{replacement}{cleaned[end:]}"

        return cleaned.strip().strip(".-").strip()

    @staticmethod
    def _last_match_start(pattern: re.Pattern[str], name: str) -> int | None:
        matches = list(pattern.finditer(name))
        return matches[-1].start() if matches else None

    @classmethod
    def _resolution_anchor(cls, name: str, resolution: str) -> int | None:
        unknown_resolution = resolution.strip().casefold() in {"other", "unknown"}
        if resolution and not unknown_resolution:
            resolution_pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(resolution)}(?![A-Za-z0-9])", re.IGNORECASE)
            anchor = cls._last_match_start(resolution_pattern, name)
            if anchor is not None:
                return anchor
        anchor = cls._last_match_start(cls._resolution_anchor_pattern, name)
        if anchor is not None:
            return anchor

        alias_matches = list(cls._resolution_alias_anchor_pattern.finditer(name))
        if unknown_resolution:
            # OTHER/UNKNOWN cannot confirm a bare 4K/8K title word. A video
            # modifier supplies enough context to treat the alias as technical.
            alias_matches = [match for match in alias_matches if match.group("modifier")]
        return alias_matches[-1].start() if alias_matches else None

    @classmethod
    def _source_anchor(cls, name: str, source: str) -> int | None:
        anchor = cls._last_match_start(cls._source_anchor_pattern, name)
        if anchor is not None:
            return anchor

        if source and source.strip().casefold() != "web":
            source_parts = [re.escape(part) for part in re.split(r"[ .]+", source.strip()) if part]
            if source_parts:
                source_expression = r"[ .]+".join(source_parts)
                source_pattern = re.compile(rf"(?<![A-Za-z0-9]){source_expression}(?![A-Za-z0-9])", re.IGNORECASE)
                anchor = cls._last_match_start(source_pattern, name)
                if anchor is not None:
                    return anchor
        return None

    @staticmethod
    def _release_separator(name: str, anchor: int | None = None) -> str:
        if anchor is not None and anchor > 0:
            preceding_character = name[anchor - 1]
            if preceding_character in ".-":
                return preceding_character
            if preceding_character.isspace():
                return " "
        return "." if "." in name and " " not in name else " "

    @staticmethod
    def _group_anchor(name: str, tag: str) -> int | None:
        group = tag.strip()
        while group.startswith("-"):
            group = group[1:].strip()
        if not group:
            return None
        match = re.search(rf"-{re.escape(group)}$", name, re.IGNORECASE)
        return match.start() if match else None

    @classmethod
    def _insert_audio_tag(cls, name: str, tag_kind: str, meta: Meta) -> str:
        resolution_anchor = cls._resolution_anchor(name, meta.resolution or "")
        source_anchor = cls._source_anchor(name, meta.source or "") if resolution_anchor is None else None
        technical_anchor = resolution_anchor if resolution_anchor is not None else source_anchor

        if technical_anchor is not None:
            separator = cls._release_separator(name, technical_anchor)
            rendered_tag = f"ViE{separator}DUB" if tag_kind == "dub" else "ViE"
            if technical_anchor > 0 and (name[technical_anchor - 1] in ".-" or name[technical_anchor - 1].isspace()):
                return f"{name[:technical_anchor]}{rendered_tag}{separator}{name[technical_anchor:]}"
            prefix_separator = separator if technical_anchor > 0 else ""
            return f"{name[:technical_anchor]}{prefix_separator}{rendered_tag}{separator}{name[technical_anchor:]}"

        group_anchor = cls._group_anchor(name, meta.tag or "")
        if group_anchor is not None:
            separator = cls._release_separator(name, group_anchor)
            rendered_tag = f"ViE{separator}DUB" if tag_kind == "dub" else "ViE"
            return f"{name[:group_anchor]}{separator}{rendered_tag}{name[group_anchor:]}"

        separator = cls._release_separator(name)
        rendered_tag = f"ViE{separator}DUB" if tag_kind == "dub" else "ViE"
        return f"{name}{separator}{rendered_tag}" if name else rendered_tag

    async def get_name(self, meta: Meta) -> dict[str, str]:
        name = meta.name
        metadata_tag = self._metadata_audio_tag(meta)
        existing_tag = self._existing_audio_tag(name)

        if metadata_tag is not None or existing_tag is not None:
            tag_kind = "dub" if "dub" in (metadata_tag, existing_tag) else "vie"
            cleaned_name = self._remove_existing_audio_tags(name)
            name = self._insert_audio_tag(cleaned_name, tag_kind, meta)

        return {"name": add_incomplete_pack_marker(name, meta, self.tracker)}

    @staticmethod
    def _resolve_tmdb_id(meta: Meta) -> int:
        for raw_id in (meta.tmdb, meta.tmdb_id):
            try:
                tmdb_id = int(raw_id or 0)
            except TypeError, ValueError:
                continue
            if tmdb_id > 0:
                return tmdb_id
        return 0

    async def get_tmdb(self, meta: Meta) -> dict[str, str]:
        return {"tmdb": str(self._resolve_tmdb_id(meta))}

    async def get_additional_data(self, meta: Meta) -> dict[str, str]:
        return {
            "mod_queue_opt_in": await self.get_flag(meta, "modq"),
            "draft_queue_opt_in": await self.get_flag(meta, "draft"),
        }

    def _wants_torrent_details(self, meta: Meta) -> bool:
        if meta.category in ("MOVIE", "TV"):
            return True
        return super()._wants_torrent_details(meta)

    @classmethod
    def _entry_audio_slot(cls, entry: dict[str, Any]) -> str:
        name = str(entry.get("name") or "")
        tag = cls._existing_audio_tag(name)
        if tag == "dub":
            return "ViE DUB"
        if tag == "vie":
            return "ViE"
        return "Original"

    @classmethod
    def _meta_audio_slot(cls, meta: Meta) -> str:
        tag = cls._existing_audio_tag(meta.name or "") or cls._metadata_audio_tag(meta)
        if tag == "dub":
            return "ViE DUB"
        if tag == "vie":
            return "ViE"
        return "Original"

    @classmethod
    def _has_vietnamese_subtitles_meta(cls, meta: Meta) -> bool:
        raw_subs = meta.subtitle_languages or []
        subs = [raw_subs] if isinstance(raw_subs, str) else raw_subs
        for sub in subs:
            if not isinstance(sub, str):
                continue
            norm = cls._normalized_words(sub)
            if cls._vietnamese_language_tokens.intersection(norm.split()) or "tieng viet" in norm:
                return True

        mediainfo = meta.mediainfo
        if isinstance(mediainfo, dict):
            media = mediainfo.get("media")
            if isinstance(media, dict):
                tracks = media.get("track", [])
                if isinstance(tracks, list):
                    for track in tracks:
                        if not isinstance(track, dict):
                            continue
                        if str(track.get("@type", "")).casefold() == "text":
                            for k in ("Language", "Title", "language", "title"):
                                val = track.get(k)
                                if isinstance(val, str) and val.strip():
                                    norm = cls._normalized_words(val)
                                    if cls._vietnamese_language_tokens.intersection(norm.split()) or "tieng viet" in norm:
                                        return True
        return False

    @classmethod
    def _entry_has_mediainfo(cls, entry: dict[str, Any]) -> bool:
        media_info = entry.get("media_info") or entry.get("bd_info")
        return bool(isinstance(media_info, str) and media_info.strip())

    @classmethod
    def _has_vietnamese_subtitles_entry(cls, entry: dict[str, Any]) -> bool:
        raw_subs = entry.get("subtitle_languages") or []
        subs = [raw_subs] if isinstance(raw_subs, str) else raw_subs
        if isinstance(subs, (list, tuple, set, frozenset)):
            for sub in subs:
                norm = cls._normalized_words(str(sub))
                if cls._vietnamese_language_tokens.intersection(norm.split()) or "tieng viet" in norm:
                    return True

        name = str(entry.get("name") or "")
        if re.search(r"(?i)\b(?:vietsub|subviet)\b", name):
            return True

        media_info = str(entry.get("media_info") or "")
        if media_info:
            text_sections = re.findall(r"Text(?: #\d+)?\s*\n(.*?)(?=\n\n(?:Audio|Video|Text|Menu)|$)", media_info, re.DOTALL | re.IGNORECASE)
            for sec in text_sections:
                sec_norm = cls._normalized_words(sec)
                if any(t in sec_norm for t in ("vietnamese", "tieng viet")):
                    return True
        return False

    @classmethod
    def _is_bad_release_group(cls, name: str) -> bool:
        if not name:
            return False
        pattern = r"[-._\s\[](?:" + "|".join(re.escape(g) for g in cls.bad_release_groups) + r")([.\s\]]|$)"
        return bool(re.search(pattern, name, re.IGNORECASE))

    @classmethod
    def _count_vietnamese_audio_tracks_meta(cls, meta: Meta) -> int:
        mediainfo = meta.mediainfo
        if isinstance(mediainfo, dict):
            media = mediainfo.get("media")
            if isinstance(media, dict):
                raw_tracks = media.get("track", [])
                if isinstance(raw_tracks, list):
                    count = 0
                    for raw_track in raw_tracks:
                        if not isinstance(raw_track, dict):
                            continue
                        if str(raw_track.get("@type", "")).casefold() != "audio":
                            continue
                        is_vi = False
                        for key in ("Language", "language"):
                            val = raw_track.get(key)
                            if isinstance(val, str) and val.strip():
                                norm = cls._normalized_words(val)
                                if cls._vietnamese_language_tokens.intersection(norm.split()) or "tieng viet" in norm:
                                    is_vi = True
                                    break
                        if not is_vi:
                            for key in ("Title", "title", "title_string"):
                                val = raw_track.get(key)
                                if isinstance(val, str) and val.strip():
                                    norm = cls._normalized_words(val)
                                    if any(p.search(norm) for p in cls._dub_title_tokens) or any(p.search(norm) for p in cls._voice_over_title_tokens):
                                        is_vi = True
                                        break
                        if is_vi:
                            count += 1
                    if count > 0:
                        return count

        raw_text = str(mediainfo or "")
        if raw_text and "Audio" in raw_text:
            audio_sections = re.findall(r"Audio(?: #\d+)?\s*\n(.*?)(?=\n\n(?:Audio|Video|Text|Menu)|$)", raw_text, re.DOTALL | re.IGNORECASE)
            if audio_sections:
                count = 0
                for sec in audio_sections:
                    sec_norm = cls._normalized_words(sec)
                    if any(t in sec_norm for t in ("vietnamese", "tieng viet")) or any(p.search(sec_norm) for p in cls._dub_title_tokens) or any(p.search(sec_norm) for p in cls._voice_over_title_tokens):
                        count += 1
                if count > 0:
                    return count

        return 2 if cls._has_dual_vietnamese_audio_meta(meta) else (1 if cls._metadata_audio_tag(meta) else 0)

    @classmethod
    def _count_vietnamese_audio_tracks_entry(cls, entry: dict[str, Any]) -> int:
        media_info = str(entry.get("media_info") or "")
        if media_info:
            audio_sections = re.findall(r"Audio(?: #\d+)?\s*\n(.*?)(?=\n\n(?:Audio|Video|Text|Menu)|$)", media_info, re.DOTALL | re.IGNORECASE)
            if audio_sections:
                count = 0
                for sec in audio_sections:
                    sec_norm = cls._normalized_words(sec)
                    if any(t in sec_norm for t in ("vietnamese", "tieng viet")) or any(p.search(sec_norm) for p in cls._dub_title_tokens) or any(p.search(sec_norm) for p in cls._voice_over_title_tokens):
                        count += 1
                if count > 0:
                    return count

        return 2 if cls._has_dual_vietnamese_audio_entry(entry) else (1 if cls._existing_audio_tag(str(entry.get("name") or "")) else 0)

    @classmethod
    def _has_dual_vietnamese_audio_meta(cls, meta: Meta) -> bool:
        normalized_titles = [cls._normalized_words(title) for title in cls._extract_audio_titles(meta)]
        has_dub = any(pattern.search(title) for title in normalized_titles for pattern in cls._dub_title_tokens)
        has_vie = any(pattern.search(title) for title in normalized_titles for pattern in cls._voice_over_title_tokens)
        return has_dub and has_vie

    @classmethod
    def _has_dual_vietnamese_audio_entry(cls, entry: dict[str, Any]) -> bool:
        media_info = str(entry.get("media_info") or "")
        if not media_info:
            return False
        audio_sections = re.findall(r"Audio(?: #\d+)?\s*\n(.*?)(?=\n\n(?:Audio|Video|Text|Menu)|$)", media_info, re.DOTALL | re.IGNORECASE)
        has_dub = False
        has_vie = False
        for sec in audio_sections:
            sec_norm = cls._normalized_words(sec)
            if any(pattern.search(sec_norm) for pattern in cls._dub_title_tokens):
                has_dub = True
            elif any(pattern.search(sec_norm) for pattern in cls._voice_over_title_tokens):
                has_vie = True
        return has_dub and has_vie

    _streaming_service_pattern = re.compile(
        r"(?<![A-Za-z0-9])(?P<srv>AMZN|Amazon|NF|Netflix|DSNP|ATVP|AppleTV\+|HMAX|MAX|PCOK|PMTP|HULU|CR|Crunchyroll|STAN|MA|iT|iTunes|BCORE|MUBI|VIKI|IQ|WETV|VIU|FPT|TV360|VIEON|GALAXY|KPLUS|DANET|BILI|BILIBILI|YOUKU|TENCENT)(?=[ .-]+(?:WEB[ .-]?(?:DL|Rip)|WEB\b))",
        re.IGNORECASE,
    )
    _undetermined_lang_tokens = frozenset({"", "und", "unknown", "unspecified", "undefined", "zxx", "mul"})

    @classmethod
    def _extract_streaming_service(cls, name: str, meta_service: str | None = None) -> str | None:
        if meta_service and str(meta_service).strip():
            norm = str(meta_service).strip().upper()
            aliases = {"AMAZON": "AMZN", "NETFLIX": "NF", "APPLETV+": "ATVP", "CRUNCHYROLL": "CR", "ITUNES": "IT", "BILIBILI": "BILI"}
            return aliases.get(norm, norm)
        match = cls._streaming_service_pattern.search(name or "")
        if not match:
            return None
        norm = match.group("srv").upper()
        aliases = {"AMAZON": "AMZN", "NETFLIX": "NF", "APPLETV+": "ATVP", "CRUNCHYROLL": "CR", "ITUNES": "IT", "BILIBILI": "BILI"}
        return aliases.get(norm, norm)

    @classmethod
    def _video_bitrate_kbps_meta(cls, meta: Meta) -> int | None:
        """Extract strictly the Video stream bitrate (kbps), never OverallBitRate (so audio tracks cannot inflate it)."""
        from src.slot_rules.profile import _bitrate_kbps, parse_mediainfo_text

        mediainfo = meta.mediainfo
        if isinstance(mediainfo, dict):
            media = mediainfo.get("media")
            if isinstance(media, dict):
                tracks = media.get("track", [])
                if isinstance(tracks, list):
                    for track in tracks:
                        if not isinstance(track, dict):
                            continue
                        if str(track.get("@type", "")).casefold() == "video":
                            raw = track.get("BitRate") or track.get("BitRate_Nominal")
                            if raw is not None:
                                try:
                                    val = int(float(str(raw)) / 1000)
                                    if val > 0:
                                        return val
                                except (ValueError, TypeError):
                                    pass
                            for str_key in ("BitRate_String", "BitRate_Nominal_String"):
                                parsed = _bitrate_kbps(str(track.get(str_key) or ""))
                                if parsed and parsed > 0:
                                    return parsed
        raw_text = str(mediainfo or "")
        if raw_text and "video" in raw_text.lower():
            for sec_name, fields in parse_mediainfo_text(raw_text):
                if sec_name == "video":
                    parsed = _bitrate_kbps(fields.get("bit rate") or fields.get("nominal bit rate"))
                    if parsed and parsed > 0:
                        return parsed
        return None

    @classmethod
    def _video_bitrate_kbps_entry(cls, entry: dict[str, Any]) -> int | None:
        """Extract strictly the Video stream bitrate (kbps) from an entry's MediaInfo text."""
        from src.slot_rules.profile import _bitrate_kbps, parse_mediainfo_text

        media_info = str(entry.get("media_info") or "")
        if not media_info or "video" not in media_info.lower():
            return None
        for sec_name, fields in parse_mediainfo_text(media_info):
            if sec_name == "video":
                parsed = _bitrate_kbps(fields.get("bit rate") or fields.get("nominal bit rate"))
                if parsed and parsed > 0:
                    return parsed
        return None

    @classmethod
    def _normalize_lang_code(cls, value: str | None) -> str | None:
        from src.slot_rules.profile import _language_code

        if not value:
            return None
        raw = str(value).strip()
        if not raw or raw.casefold() in cls._undetermined_lang_tokens:
            return "und"
        norm = cls._normalized_words(raw)
        if cls._vietnamese_language_tokens.intersection(norm.split()) or "tieng viet" in norm:
            return "vi"
        code = _language_code(raw)
        return code if code else raw.casefold()

    @classmethod
    def _has_audio_bloat_meta(cls, meta: Meta) -> bool:
        """Return True if the upload has undetermined (und) audio tracks or foreign audio bloat."""
        from src.slot_rules.profile import parse_mediainfo_text

        orig_raw = getattr(meta, "original_language", None) or meta.get("original_language")
        if isinstance(orig_raw, list):
            orig_raw = orig_raw[0] if orig_raw else None
        orig_code = cls._normalize_lang_code(str(orig_raw)) if orig_raw else None
        if orig_code == "und":
            orig_code = None

        track_langs: list[str] = []
        mediainfo = meta.mediainfo
        if isinstance(mediainfo, dict):
            media = mediainfo.get("media")
            if isinstance(media, dict):
                tracks = media.get("track", [])
                if isinstance(tracks, list):
                    for track in tracks:
                        if not isinstance(track, dict) or str(track.get("@type", "")).casefold() != "audio":
                            continue
                        title = str(track.get("Title") or track.get("title") or "")
                        if "commentary" in title.casefold():
                            continue
                        lang_val = track.get("Language") or track.get("language") or track.get("Language_String")
                        if not lang_val or str(lang_val).strip().casefold() in cls._undetermined_lang_tokens:
                            # Check if Vietnamese title markers identify it
                            title_norm = cls._normalized_words(title)
                            if any(p.search(title_norm) for p in cls._dub_title_tokens) or any(p.search(title_norm) for p in cls._voice_over_title_tokens):
                                track_langs.append("vi")
                            else:
                                return True
                        else:
                            track_langs.append(cls._normalize_lang_code(str(lang_val)) or "und")

        if not track_langs and isinstance(mediainfo, str) and "audio" in mediainfo.lower():
            for sec_name, fields in parse_mediainfo_text(mediainfo):
                if sec_name != "audio":
                    continue
                if "commentary" in fields.get("title", "").casefold():
                    continue
                lang_val = fields.get("language", "")
                if not lang_val or lang_val.strip().casefold() in cls._undetermined_lang_tokens:
                    return True
                track_langs.append(cls._normalize_lang_code(lang_val) or "und")

        if not track_langs and meta.audio_languages:
            raw_list = [meta.audio_languages] if isinstance(meta.audio_languages, str) else list(meta.audio_languages)
            for item in raw_list:
                track_langs.append(cls._normalize_lang_code(str(item)) or "und")

        if not track_langs:
            return False

        if "und" in track_langs:
            return True

        distinct_langs = set(track_langs)
        if orig_code:
            allowed = {"vi", orig_code}
            return not distinct_langs.issubset(allowed)

        # Fallback when original_language is unknown: at most 1 non-Vietnamese language is allowed
        non_vi = distinct_langs - {"vi"}
        return len(non_vi) >= 2

    @classmethod
    def _has_audio_bloat_entry(cls, entry: dict[str, Any], orig_lang: str | None = None) -> bool:
        """Return True if an existing tracker entry has undetermined (und) audio or foreign audio bloat."""
        from src.slot_rules.profile import parse_mediainfo_text

        media_info = str(entry.get("media_info") or "")
        if not media_info or "audio" not in media_info.lower():
            return False

        orig_code = cls._normalize_lang_code(orig_lang) if orig_lang else None
        if orig_code == "und":
            orig_code = None

        track_langs: list[str] = []
        for sec_name, fields in parse_mediainfo_text(media_info):
            if sec_name != "audio":
                continue
            title = fields.get("title", "")
            if "commentary" in title.casefold():
                continue
            lang_val = fields.get("language", "")
            if not lang_val or lang_val.strip().casefold() in cls._undetermined_lang_tokens:
                title_norm = cls._normalized_words(title)
                if any(p.search(title_norm) for p in cls._dub_title_tokens) or any(p.search(title_norm) for p in cls._voice_over_title_tokens):
                    track_langs.append("vi")
                else:
                    return True
            else:
                track_langs.append(cls._normalize_lang_code(lang_val) or "und")

        if not track_langs:
            return False
        if "und" in track_langs:
            return True

        distinct_langs = set(track_langs)
        if orig_code:
            allowed = {"vi", orig_code}
            return not distinct_langs.issubset(allowed)

        non_vi = distinct_langs - {"vi"}
        return len(non_vi) >= 2

    @classmethod
    def _hdr_flags_from_meta(cls, meta: Meta) -> frozenset[str]:
        hdr = hdr_from_meta_value(getattr(meta, "hdr", None))
        if hdr:
            return hdr
        return hdr_from_name(str(getattr(meta, "name", "") or ""))

    @classmethod
    def _hdr_flags_from_entry(cls, entry: dict[str, Any]) -> frozenset[str]:
        return hdr_from_name(str(entry.get("name") or ""))

    @classmethod
    def _dynamic_range_slot(cls, hdr: frozenset[str] | set[str]) -> str:
        if not hdr:
            return "SDR"
        if hdr == {DV}:
            return "DV"
        return "HDR"

    @classmethod
    def _hdr_rank_flags(cls, hdr: frozenset[str] | set[str]) -> int:
        if DV in hdr and HDR10P in hdr:
            return 4
        if (DV in hdr and HDR10 in hdr) or HDR10P in hdr:
            return 3
        if HDR10 in hdr:
            return 2
        if PQ10 in hdr or HLG in hdr:
            return 1
        return 0

    @classmethod
    def _expanded_hdr_flags(cls, hdr: frozenset[str] | set[str]) -> frozenset[str]:
        base = frozenset(hdr)
        return base | {HDR10} if HDR10P in base else base

    def _apply_vietnamese_trump_rules(self, meta: Meta, dupes: list[dict[str, Any]]) -> None:
        upload_slot = self._meta_audio_slot(meta)
        upload_hdr_flags = self._hdr_flags_from_meta(meta)
        upload_hdr_slot = self._dynamic_range_slot(upload_hdr_flags)
        has_vi_sub_upload = self._has_vietnamese_subtitles_meta(meta)
        has_dual_vi_upload = self._has_dual_vietnamese_audio_meta(meta)
        upload_vi_audio_count = self._count_vietnamese_audio_tracks_meta(meta)
        upload_name = meta.name or ""
        upload_res = SD if getattr(meta, "sd", False) else (normalize_resolution(getattr(meta, "resolution", None)) or resolution_from_name(upload_name))
        upload_kind = kind_from_meta(meta) or kind_from_name(upload_name)
        upload_codec = codec_from_text(f"{getattr(meta, 'video_encode', '')} {getattr(meta, 'video_codec', '')}") or codec_from_text(upload_name)
        upload_edition = editions_from_text(getattr(meta, "edition", None)) | editions_from_text(upload_name)
        upload_has_bloat = self._has_audio_bloat_meta(meta)
        upload_video_kbps = self._video_bitrate_kbps_meta(meta)
        upload_srv = self._extract_streaming_service(upload_name, getattr(meta, "service", None))
        orig_raw = getattr(meta, "original_language", None) or meta.get("original_language")
        if isinstance(orig_raw, list):
            orig_raw = orig_raw[0] if orig_raw else None
        orig_lang_str = str(orig_raw) if orig_raw else None

        for entry in dupes:
            if not isinstance(entry, dict):
                continue
            entry_name = str(entry.get("name") or "")
            entry_slot = self._entry_audio_slot(entry)
            entry_hdr_flags = self._hdr_flags_from_entry(entry)
            entry_hdr_slot = self._dynamic_range_slot(entry_hdr_flags)
            entry_res = normalize_resolution(cast(str | None, entry.get("res"))) or resolution_from_name(entry_name)
            entry_kind = kind_from_type_label(cast(str | None, entry.get("type"))) or kind_from_name(entry_name)
            entry_mi = _traits_from_mediainfo_text(cast(str | None, entry.get("media_info")))
            entry_codec = entry_mi.codec or codec_from_text(entry_name)
            entry_edition = editions_from_text(entry_name)

            # Safeguard: Do not cross-trump between TV and Movie releases
            if meta.category == "MOVIE" and self._is_tv_release_name(entry_name):
                if entry.get("trumpable", False):
                    entry["trumpable"] = False
                continue
            if meta.category == "TV" and not self._is_tv_release_name(entry_name):
                if entry.get("trumpable", False):
                    entry["trumpable"] = False
                continue

            # Different slot (audio, dynamic range, resolution, codec, or edition): cannot trump cross-slot.
            # Reset trumpable if tracker API marked it.
            if (
                upload_slot != entry_slot
                or upload_hdr_slot != entry_hdr_slot
                or (upload_res and entry_res and upload_res != entry_res)
                or (upload_codec and entry_codec and upload_codec != entry_codec)
                or upload_edition != entry_edition
            ):
                if entry.get("trumpable", False):
                    entry["trumpable"] = False
                continue

            # Safeguard: An upload with audio bloat MUST NEVER trump a clean torrent without audio bloat
            entry_has_bloat = self._has_audio_bloat_entry(entry, orig_lang_str)
            if upload_has_bloat and not entry_has_bloat:
                if entry.get("trumpable", False):
                    entry["trumpable"] = False
                logger.debug(
                    f"{self.tracker}: Skipping trump of torrent {entry.get('id')} ({entry_name}) "
                    f"because your upload contains audio bloat while the existing torrent has clean audio."
                )
                continue

            # 1. Bad Release Group trumping (within same resolution/codec/HDR/audio slot; WEB-DL may also replace WEBRip bad group)
            if (
                (not upload_kind or not entry_kind or upload_kind == entry_kind or (upload_kind == WEBDL and entry_kind == WEBRIP))
                and self._is_bad_release_group(entry_name)
                and not self._is_bad_release_group(upload_name)
            ):
                entry["trumpable"] = True
                entry["trump_reason"] = "bad_release_group"
                logger.info(
                    f"[bold green]{self.tracker}: Torrent {entry.get('id')} ({entry_name}) "
                    f"is from a bad release group while your upload is a proper release. Marked as trumpable![/bold green]"
                )
                continue

            # Different release type (e.g. WEB-DL vs Encode vs Remux): cannot trump across slots
            if upload_kind and entry_kind and upload_kind != entry_kind:
                if entry.get("trumpable", False):
                    entry["trumpable"] = False
                continue

            # 2. Subtitle trumping within same slot (Original, ViE, ViE DUB)
            if has_vi_sub_upload:
                if not self._entry_has_mediainfo(entry):
                    logger.debug(
                        f"{self.tracker}: Cannot confirm if torrent {entry.get('id')} ({entry_name}) "
                        f"lacks Vietnamese subtitles because MediaInfo is unavailable. Trumping skipped for safety."
                    )
                elif not self._has_vietnamese_subtitles_entry(entry):
                    entry["trumpable"] = True
                    entry["trump_reason"] = "missing_vietnamese_subtitles"
                    logger.info(
                        f"[bold green]{self.tracker}: Torrent {entry.get('id')} ({entry_name}) "
                        f"lacks Vietnamese subtitles while your upload includes them. Marked as trumpable![/bold green]"
                    )
                    continue

            # 3. Audio track count trumping within ViE / ViE DUB slots
            if upload_slot in ("ViE", "ViE DUB"):
                if not self._entry_has_mediainfo(entry):
                    logger.debug(
                        f"{self.tracker}: Cannot compare Vietnamese audio tracks for torrent {entry.get('id')} ({entry_name}) "
                        f"because MediaInfo is unavailable. Trumping skipped for safety."
                    )
                else:
                    entry_vi_audio_count = self._count_vietnamese_audio_tracks_entry(entry)
                    if (
                        (has_dual_vi_upload and not self._has_dual_vietnamese_audio_entry(entry) and entry_vi_audio_count >= 1)
                        or (upload_vi_audio_count > entry_vi_audio_count and entry_vi_audio_count >= 1)
                    ):
                        entry["trumpable"] = True
                        if has_dual_vi_upload and not self._has_dual_vietnamese_audio_entry(entry):
                            entry["trump_reason"] = "missing_dual_vietnamese_audio"
                        else:
                            entry["trump_reason"] = "fewer_vietnamese_audio_tracks"
                        logger.info(
                            f"[bold green]{self.tracker}: Torrent {entry.get('id')} ({entry_name}) "
                            f"has fewer Vietnamese audio tracks ({entry_vi_audio_count}) while your upload has {upload_vi_audio_count}. Marked as trumpable![/bold green]"
                        )
                        continue

            # 4. Broader HDR package upgrade within the same HDR slot (e.g. DV+HDR10+ or DV+HDR10 over HDR10)
            if (
                upload_hdr_slot == "HDR"
                and not upload_has_bloat
                and not self._is_bad_release_group(upload_name)
                and self._hdr_rank_flags(upload_hdr_flags) > self._hdr_rank_flags(entry_hdr_flags)
                and self._expanded_hdr_flags(entry_hdr_flags) <= self._expanded_hdr_flags(upload_hdr_flags)
            ):
                entry_has_vi_sub = self._has_vietnamese_subtitles_entry(entry) if self._entry_has_mediainfo(entry) else False
                entry_vi_audio_count = self._count_vietnamese_audio_tracks_entry(entry) if self._entry_has_mediainfo(entry) else 0
                if (has_vi_sub_upload or not entry_has_vi_sub) and upload_vi_audio_count >= entry_vi_audio_count:
                    entry["trumpable"] = True
                    entry["trump_reason"] = "hdr_upgrade"
                    logger.info(
                        f"[bold green]{self.tracker}: Torrent {entry.get('id')} ({entry_name}) "
                        f"has a narrower HDR package than your upload. Marked as trumpable![/bold green]"
                    )
                    continue

            # 5. Different Streaming Service Video Bitrate Upgrade Trump (WEB-DL only, clean audio required)
            entry_srv = self._extract_streaming_service(entry_name)
            if (
                upload_kind == WEBDL
                and entry_kind == WEBDL
                and not upload_has_bloat
                and not self._is_bad_release_group(upload_name)
                and upload_srv
                and entry_srv
                and upload_srv != entry_srv
                and upload_video_kbps
                and self._entry_has_mediainfo(entry)
                and self._expanded_hdr_flags(entry_hdr_flags) <= self._expanded_hdr_flags(upload_hdr_flags)
            ):
                # Ensure upload does not downgrade Vietnamese subtitles or Vietnamese audio track count
                entry_has_vi_sub = self._has_vietnamese_subtitles_entry(entry)
                entry_vi_audio_count = self._count_vietnamese_audio_tracks_entry(entry)
                if (has_vi_sub_upload or not entry_has_vi_sub) and upload_vi_audio_count >= entry_vi_audio_count:
                    entry_video_kbps = self._video_bitrate_kbps_entry(entry)
                    if entry_video_kbps and upload_video_kbps >= int(entry_video_kbps * 1.20) and (upload_video_kbps - entry_video_kbps) >= 500:
                        entry["trumpable"] = True
                        entry["trump_reason"] = "higher_video_bitrate"
                        logger.info(
                            f"[bold green]{self.tracker}: Torrent {entry.get('id')} ({entry_name}) "
                            f"is from {entry_srv} ({entry_video_kbps} kbps video) while your clean {upload_srv} upload has {upload_video_kbps} kbps video. Marked as trumpable![/bold green]"
                        )

    async def get_search_urls(self, meta: Meta, request_params: Any) -> list[tuple[str, Any, bool]]:
        # Always scope search by category_id to prevent TMDB ID collisions
        # between Movies and TV shows (e.g. TMDB 8358 is Cast Away [Movie] and Lie to Me [TV])
        cat_info = await self.get_category_id(meta)
        cat_id = cat_info.get("category_id")
        if cat_id and cat_id != "0":
            has_cat = any(k == "categories[]" for k, _ in request_params)
            if not has_cat:
                request_params = list(request_params)
                request_params.append(("categories[]", cat_id))
        return await super().get_search_urls(meta, request_params)

    async def search_existing(self, meta: Meta) -> list[dict[str, Any]]:
        dupes = await super().search_existing(meta)
        # Filter out cross-category duplicates (e.g. TV results when searching for Movie)
        if meta.category == "MOVIE":
            dupes = [d for d in dupes if isinstance(d, dict) and not self._is_tv_release_name(str(d.get("name", "")))]
        elif meta.category == "TV":
            dupes = [d for d in dupes if isinstance(d, dict) and self._is_tv_release_name(str(d.get("name", "")))]

        self._apply_vietnamese_trump_rules(meta, dupes)
        title_releases = meta.get(f"{self.tracker}_title_releases")
        if isinstance(title_releases, list):
            if meta.category == "MOVIE":
                title_releases = [d for d in title_releases if isinstance(d, dict) and not self._is_tv_release_name(str(d.get("name", "")))]
            elif meta.category == "TV":
                title_releases = [d for d in title_releases if isinstance(d, dict) and self._is_tv_release_name(str(d.get("name", "")))]
            meta[f"{self.tracker}_title_releases"] = title_releases
            self._apply_vietnamese_trump_rules(meta, title_releases)
        return dupes

    async def find_trump_reports(self, meta: Meta, reported_id: str) -> list[dict[str, Any]] | None:
        """Trump reports already filed for a torrent on VietMediaF; None when the site could not be searched."""
        _ = meta
        headers = {"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"}
        max_retries = getattr(self, "search_max_retries", 6)
        attempt = 0
        while True:
            attempt += 1
            reports: list[dict[str, Any]] = []
            requested_cursors: set[str] = set()
            params: dict[str, str] = {"reported_torrent_id": str(reported_id)}
            req_timeout = min(30.0, 15.0 + (attempt - 1) * 5.0)
            should_retry = False
            try:
                async with httpx.AsyncClient(timeout=req_timeout) as client:
                    while True:
                        response = await client.get(f"{self.trump_reports_url}/filter", headers=headers, params=params)
                        if response.status_code == 429:
                            retry_after = response.headers.get("Retry-After")
                            try:
                                delay = max(1.0, float(retry_after)) if retry_after else 5.0
                            except (ValueError, TypeError):
                                delay = 5.0
                            if attempt < max_retries:
                                logger.warning(
                                    f"{self.tracker}: [yellow]Rate limit (429) during trump report search. "
                                    f"Retrying in {delay:.1f}s... (attempt {attempt}/{max_retries})[/yellow]"
                                )
                                await asyncio.sleep(delay)
                                should_retry = True
                                break
                            response.raise_for_status()

                        if response.status_code >= 500:
                            if attempt < max_retries:
                                delay = min(5.0 * min(attempt, 6), 30.0)
                                logger.warning(
                                    f"{self.tracker}: [yellow]HTTP {response.status_code} during trump report search. "
                                    f"Retrying in {delay:.1f}s... (attempt {attempt}/{max_retries})[/yellow]"
                                )
                                await asyncio.sleep(delay)
                                should_retry = True
                                break

                        if response.status_code != 200:
                            logger.info(f"[bold red]{self.tracker}: failed to search trump reports. HTTP Status: {response.status_code}[/bold red]")
                            return None

                        data: Any = response.json()
                        body = cast(dict[str, Any], data) if isinstance(data, dict) else {}
                        page: Any = body.get("data") if isinstance(body.get("data"), list) else body.get("results")
                        if not isinstance(page, list):
                            logger.info(f"[bold red]{self.tracker}: unexpected trump report search response.[/bold red]")
                            return None
                        for item in cast(list[Any], page):
                            if not isinstance(item, dict):
                                continue
                            entry = cast(dict[str, Any], item)
                            trumping = entry.get("trumping_torrent")
                            torrents: list[Any] = [trumping] if isinstance(trumping, dict) else cast(list[Any], trumping) if isinstance(trumping, list) else []
                            reports.append({"id": entry.get("id"), "title": entry.get("title"), "solved": entry.get("solved"), "trumping_torrent": torrents})
                        meta_info = body.get("meta")
                        next_cursor = cast(dict[str, Any], meta_info).get("next_cursor") if isinstance(meta_info, dict) else None
                        if not next_cursor:
                            return reports
                        if str(next_cursor) in requested_cursors:
                            logger.info(f"[bold red]{self.tracker}: the trump report search repeated a page.[/bold red]")
                            return None
                        requested_cursors.add(str(next_cursor))
                        params["cursor"] = str(next_cursor)

                if should_retry:
                    continue
                return reports
            except httpx.TimeoutException:
                if attempt < max_retries:
                    delay = 5.0
                    logger.warning(
                        f"{self.tracker}: [yellow]Trump report search request timed out after {req_timeout:.0f}s. "
                        f"Retrying in {delay:.1f}s... (attempt {attempt}/{max_retries})[/yellow]"
                    )
                    await asyncio.sleep(delay)
                    continue
                logger.info(f"[bold red]{self.tracker}: trump report search timed out after {max_retries} attempts.[/bold red]")
                return None
            except (httpx.HTTPError, ValueError) as e:
                if attempt < max_retries:
                    delay = 5.0
                    logger.warning(
                        f"{self.tracker}: [yellow]Network connection error ({e}) during trump report search. "
                        f"Retrying in {delay:.1f}s... (attempt {attempt}/{max_retries})[/yellow]"
                    )
                    await asyncio.sleep(delay)
                    continue
                logger.info(f"[bold red]{self.tracker}: failed to search trump reports after {max_retries} attempts: {e}[/bold red]")
                return None

    def trump_report_request(
        self,
        plan: TrumpPlan,
        trumping_id: Any,
        message: str,
        meta: Meta | None = None,
    ) -> tuple[str, dict[str, Any]]:
        from src.trackersetup import TrackerSetup

        effective_meta = copy.copy(meta) if meta is not None else Meta()
        if plan.reported_name and not effective_meta.get(f"{self.tracker}_reported_torrent_name"):
            effective_meta[f"{self.tracker}_reported_torrent_name"] = plan.reported_name
        resolved_reason = (
            getattr(plan, "trump_reason", "")
            or effective_meta.get(f"{self.tracker}_trump_reason")
            or effective_meta.trump_reason
            or plan.reason
        )
        if resolved_reason:
            effective_meta.trump_reason = resolved_reason
        if plan.comparison == "description":
            effective_meta.screenshots_in_description = True

        setup = TrackerSetup(self.config)
        formatted_message = setup._build_trump_report_message(
            meta=effective_meta,
            tracker=self.tracker,
            reported_torrent_id=str(plan.reported_id),
            trumping_torrent_id=str(trumping_id) if trumping_id else None,
            tracker_instance=self,
            plan=plan,
        )

        payload: dict[str, Any] = {
            "reported_torrent_id": plan.reported_id,
            "trumping_torrent_id": trumping_id,
            "message": formatted_message,
        }
        if plan.reported_screenshots:
            payload["screenshots_reported_torrent"] = ",".join(plan.reported_screenshots)
        if plan.trumping_screenshots:
            payload["screenshots_trumping_torrent"] = ",".join(plan.trumping_screenshots)
        return f"{self.trump_reports_url}/create", payload

    async def search_torrents(self, meta: Meta) -> list[dict[str, Any]]:
        return await self.search_existing(meta)
