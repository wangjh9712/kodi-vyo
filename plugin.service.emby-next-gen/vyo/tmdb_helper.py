# -*- coding: utf-8 -*-
"""Automatic TMDb Helper / Arctic Fuse 3 player integration for Vyo / Muvyo."""

import json

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

TMDB_HELPER_ID = "plugin.video.themoviedb.helper"
PLAYER_DIR = f"special://profile/addon_data/{TMDB_HELPER_ID}/players/"
PLAYER_PATH = f"{PLAYER_DIR}vyo.json"

VYO_PLAYER_DATA = {
    "name": "Vyo / Muvyo 找资源入库",
    "plugin": "plugin.service.emby-next-gen",
    "priority": 100,
    "is_resolvable": "false",
    "make_playlist": "false",
    "play_movie": (
        "executebuiltin://RunPlugin("
        "plugin://plugin.service.emby-next-gen/?action=tmdb_play"
        "&media_type=movie&tmdb_id={tmdb}&imdb_id={imdb}"
        "&title={title_url}&original_title={originaltitle_url}&year={year})"
    ),
    "play_episode": (
        "executebuiltin://RunPlugin("
        "plugin://plugin.service.emby-next-gen/?action=tmdb_play"
        "&media_type=tv&tmdb_id={tmdb}&imdb_id={imdb}"
        "&title={showname_url}&original_title={originaltitle_url}"
        "&season={season}&episode={episode}&year={year})"
    ),
    "search_movie": (
        "executebuiltin://RunPlugin("
        "plugin://plugin.service.emby-next-gen/?action=tmdb_play"
        "&media_type=movie&tmdb_id={tmdb}&imdb_id={imdb}"
        "&title={title_url}&original_title={originaltitle_url}&year={year}&force_search=1)"
    ),
    "search_episode": (
        "executebuiltin://RunPlugin("
        "plugin://plugin.service.emby-next-gen/?action=tmdb_play"
        "&media_type=tv&tmdb_id={tmdb}&imdb_id={imdb}"
        "&title={showname_url}&original_title={originaltitle_url}"
        "&season={season}&episode={episode}&year={year}&force_search=1)"
    ),
}


def _log(msg, level=xbmc.LOGINFO):
    xbmc.log(f"VYO.TMDB_HELPER: {msg}", level)


def _is_tmdb_helper_installed():
    if xbmc.getCondVisibility(f"System.HasAddon({TMDB_HELPER_ID})"):
        return True
    return bool(xbmcvfs.exists(f"special://home/addons/{TMDB_HELPER_ID}/"))


def _read_text(path):
    try:
        f = xbmcvfs.File(path)
        data = f.read()
        f.close()
        return data or ""
    except Exception:
        return ""


def _write_text(path, content):
    f = xbmcvfs.File(path, "w")
    try:
        f.write(content)
    finally:
        f.close()


def ensure_tmdb_helper_integration(force_default=False, silent=True):
    """Install vyo.json player into TMDb Helper and wire local-first fallback defaults."""
    if not _is_tmdb_helper_installed():
        if not silent:
            xbmcgui.Dialog().ok(
                "Vyo 联动配置",
                "未检测到 TMDb Helper 插件（plugin.video.themoviedb.helper）。\n请先安装 Arctic Fuse 3 皮肤及其依赖 TMDb Helper 后重试。",
            )
        return False

    try:
        if not xbmcvfs.exists(PLAYER_DIR):
            xbmcvfs.mkdirs(PLAYER_DIR)

        desired = json.dumps(VYO_PLAYER_DATA, ensure_ascii=False, indent=2)
        existing = _read_text(PLAYER_PATH) if xbmcvfs.exists(PLAYER_PATH) else ""
        if existing.strip() != desired.strip():
            _write_text(PLAYER_PATH, desired)
            _log(f"wrote TMDb Helper player file: {PLAYER_PATH}")

        tmdb_addon = xbmcaddon.Addon(TMDB_HELPER_ID)
        # Keep local Kodi library items highest priority (1 = Play Local Kodi Library first)
        if (tmdb_addon.getSetting("default_player_kodi") or "").strip() != "1":
            tmdb_addon.setSetting("default_player_kodi", "1")

        cur_movie = (tmdb_addon.getSetting("default_player_movies") or "").strip()
        cur_ep = (tmdb_addon.getSetting("default_player_episodes") or "").strip()

        if force_default or not cur_movie:
            tmdb_addon.setSetting("default_player_movies", "vyo.json play_movie")
        if force_default or not cur_ep:
            tmdb_addon.setSetting("default_player_episodes", "vyo.json play_episode")

        if not silent:
            xbmcgui.Dialog().ok(
                "Vyo 联动配置完成",
                "已打通 Arctic Fuse 3 / TMDb Helper 与 Vyo：\n"
                "1. 已入库影片点击播放将直接调用 Kodi 本地库秒播；\n"
                "2. 未入库影片点击播放（或按菜单键选择「Vyo 找资源 / 转存入库 / 订阅」）"
                "将直接通过 Muvyo 全网找资源转存或添加自动追更订阅。",
            )
        return True
    except Exception as err:
        _log(f"failed to configure TMDb Helper integration: {err}", xbmc.LOGWARNING)
        if not silent:
            xbmcgui.Dialog().ok("Vyo 联动配置失败", str(err))
        return False
