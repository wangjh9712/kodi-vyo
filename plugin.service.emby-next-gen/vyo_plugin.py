# -*- coding: utf-8 -*-
"""Video plugin entry point for Muvyo."""

import json
import socket
import sys
import urllib.parse

import xbmc
import xbmcgui
import xbmcplugin
import xbmcvfs

from vyo import actions

HANDLE = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].lstrip("-").isdigit() else -1
BASE_URL = sys.argv[0] if sys.argv else "plugin://plugin.service.emby-next-gen/"
ADDON_DATA = "special://profile/addon_data/plugin.service.emby-next-gen/"


def _url(action, **kwargs):
    params = {"action": action}
    params.update({k: v for k, v in kwargs.items() if v is not None})
    return f"{BASE_URL}?{urllib.parse.urlencode(params)}"


def _add_dir(label, url, is_folder=True, plot="", icon="DefaultFolder.png"):
    li = xbmcgui.ListItem(label=label)
    li.setArt({"icon": icon, "thumb": icon})
    if plot:
        li.setInfo("video", {"title": label, "plot": plot})
    xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=is_folder)


def _send_service_event(event_payload):
    """Forward a plugin request to the running service.py webservice on 127.0.0.1:57342."""
    data_send = f"EVENT {event_payload}".encode("utf-8")
    monitor = xbmc.Monitor()
    for _ in range(30):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(0.2)
            sock.connect(("127.0.0.1", 57342))
            sock.send(data_send)
            while True:
                try:
                    sock.recv(1024)
                    return True
                except socket.timeout:
                    if monitor.waitForAbort(0.1):
                        return False
        except Exception:
            if monitor.waitForAbort(0.1):
                return False
        finally:
            try:
                sock.close()
            except Exception:
                pass
    return False


def _configured_servers():
    servers = []
    try:
        _, filenames = xbmcvfs.listdir(ADDON_DATA)
        for fname in sorted(filenames):
            if fname.startswith("servers_") and fname.endswith(".json"):
                f = xbmcvfs.File(f"{ADDON_DATA}{fname}")
                raw = f.read()
                f.close()
                if raw:
                    data = json.loads(raw)
                    sid = str(data.get("ServerId") or "").strip()
                    sname = str(data.get("ServerName") or "Vyo").strip()
                    if sid:
                        servers.append((sid, sname))
    except Exception:
        pass
    return servers


def _notify_daemon(method, data=None):
    if data is None:
        xbmc.executebuiltin(f"NotifyAll(plugin.service.emby-next-gen,{method})")
    else:
        encoded = json.dumps(data, ensure_ascii=False).replace("\\", "\\\\").replace('"', '\\"')
        xbmc.executebuiltin(f'NotifyAll(plugin.service.emby-next-gen,{method},"{encoded}")')


def render_root():
    xbmcplugin.setContent(HANDLE, "files")
    for server_id, server_name in _configured_servers():
        _add_dir(
            f"[已同步媒体库] {server_name}",
            f"{BASE_URL}?mode=browse&query=NodesSynced&server={server_id}&contentsupported=video",
            is_folder=True,
            plot="浏览已同步到 Kodi 本地数据库的 Vyo 媒体库",
            icon="DefaultHardDisk.png",
        )
        _add_dir(
            f"[动态浏览媒体库] {server_name}",
            f"{BASE_URL}?mode=browse&query=NodesDynamic&server={server_id}&contentsupported=video",
            is_folder=True,
            plot="直接在线动态浏览 Vyo 服务器上的全部媒体库",
            icon="DefaultNetwork.png",
        )

    _add_dir(
        "全网搜片与一键转存入库",
        _url("search"),
        is_folder=False,
        plot="搜索 TMDB 与网盘资源并一键转存入库",
        icon="DefaultAddonsSearch.png",
    )
    _add_dir(
        "今晚看什么（Muvyo 智能推荐）",
        _url("tonight"),
        is_folder=True,
        plot="根据观影偏好推荐今晚可看影片",
        icon="DefaultMovies.png",
    )
    _add_dir(
        "订阅追更管理",
        _url("subscriptions"),
        is_folder=True,
        plot="查看 Muvyo 订阅列表并可触发立即补齐搜索",
        icon="DefaultTVShows.png",
    )
    _add_dir(
        "立即扫描并同步媒体库",
        _url("scan"),
        is_folder=False,
        plot="触发 Muvyo 媒体库扫描并增量同步到 Kodi",
        icon="DefaultAddonsUpdates.png",
    )
    _add_dir(
        "登录 Muvyo 并自动导入媒体库",
        _url("login"),
        is_folder=False,
        plot="只需登录一次 Muvyo，自动签发专属密钥并导入全部媒体库",
        icon="DefaultUser.png",
    )
    _add_dir(
        "配置 TMDb Helper / 皮肤搜索推荐联动",
        _url("setup_tmdb"),
        is_folder=False,
        plot="打通 Arctic Fuse 3 皮肤 TMDB 推荐与搜索到 Muvyo 播放/找资源入库",
        icon="DefaultAddonVideo.png",
    )
    _add_dir(
        "测试 Muvyo 连接状态",
        _url("test"),
        is_folder=False,
        plot="检查 Muvyo MCP 服务连通性与媒体服务在线状态",
        icon="DefaultIconInfo.png",
    )
    _add_dir(
        "插件设置",
        _url("settings"),
        is_folder=False,
        plot="打开 Muvyo 设置",
        icon="DefaultAddon.png",
    )
    xbmcplugin.endOfDirectory(HANDLE)


def render_tonight():
    xbmcplugin.setContent(HANDLE, "movies")
    client = actions.get_client(prompt_if_missing=True)
    if not client:
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return
    try:
        picks = client.recommend_tonight(limit=12)
        for p in picks:
            yr = f" ({p['year']})" if p.get("year") else ""
            reasons = " / ".join(p.get("reasons") or [])
            label = f"{p['title']}{yr}" + (f"  -  {reasons}" if reasons else "")
            _add_dir(
                label,
                _url("search", q=p["title"]),
                is_folder=False,
                plot=reasons or p["title"],
                icon="DefaultMovies.png",
            )
        xbmcplugin.endOfDirectory(HANDLE)
    except Exception as err:
        if actions._is_auth_error(err):
            actions._prompt_relogin_on_auth_error(err)
        else:
            xbmcgui.Dialog().ok("今晚看什么获取失败", str(err))
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)


def render_subscriptions():
    xbmcplugin.setContent(HANDLE, "files")
    client = actions.get_client(prompt_if_missing=True)
    if not client:
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return
    try:
        subs = client.list_subscriptions(limit=30)
        if not subs:
            _add_dir("（当前暂无订阅）", _url("search"), is_folder=False, icon="DefaultTVShows.png")
        for s in subs:
            ep_info = f" ({s['existing_episodes']}/{s['total_episodes']}集)" if s.get("total_episodes") else ""
            season = f" S{s['season']:02d}" if s.get("season") else ""
            status = f" [{s['status']}]" if s.get("status") else ""
            label = f"{s['title']}{season}{ep_info}{status}"
            _add_dir(
                label,
                _url("sub_search", sub_id=str(s["id"]), title=s["title"]),
                is_folder=False,
                plot="点击立即触发 Muvyo 搜索补齐该订阅",
                icon="DefaultTVShows.png",
            )
        xbmcplugin.endOfDirectory(HANDLE)
    except Exception as err:
        if actions._is_auth_error(err):
            actions._prompt_relogin_on_auth_error(err)
        else:
            xbmcgui.Dialog().ok("订阅列表获取失败", str(err))
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)


def main():
    raw_qs = sys.argv[2] if len(sys.argv) > 2 else ""
    qs = raw_qs[1:] if raw_qs.startswith("?") else raw_qs
    params = dict(urllib.parse.parse_qsl(qs))

    # Forward standard Emby-Next-Gen dynamic/synced routes (?mode=...) to service.py daemon
    if "mode" in params:
        content_supported = params.get("contentsupported") or "video"
        safe_qs = (raw_qs if raw_qs.startswith("?") else f"?{raw_qs}").replace(" ", "%20")
        ok = _send_service_event(f"{content_supported};{HANDLE};{safe_qs}")
        if not ok and HANDLE >= 0:
            xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    action = params.get("action") or "root"

    if action == "root":
        render_root()
    elif action == "search":
        actions.action_search_and_transfer(params.get("q") or "")
    elif action == "tonight":
        render_tonight()
    elif action == "subscriptions":
        render_subscriptions()
    elif action == "sub_search":
        client = actions.get_client(prompt_if_missing=True)
        if client:
            sub_id = int(params.get("sub_id") or 0)
            title = params.get("title") or ""
            try:
                res = client.propose_search_subscription(subscription_id=sub_id)
                xbmcgui.Dialog().notification("Muvyo 订阅补齐", res.get("message") or f"已触发《{title}》搜索", xbmcgui.NOTIFICATION_INFO, 4000)
                actions.start_ingestion_tracker(client, title, subscription_id=sub_id)
            except Exception as err:
                if actions._is_auth_error(err):
                    actions._prompt_relogin_on_auth_error(err)
                else:
                    xbmcgui.Dialog().ok("触发订阅搜索失败", str(err))
    elif action == "tmdb_play":
        payload = {
            "media_type": params.get("media_type") or "movie",
            "tmdb_id": params.get("tmdb_id") or "",
            "title": params.get("title") or "",
            "original_title": params.get("original_title") or "",
            "year": params.get("year") or "",
            "season": params.get("season") or "",
            "episode": params.get("episode") or "",
            "force_search": params.get("force_search") in ("1", "true", "yes"),
        }
        _notify_daemon("muvyo_tmdb_play", payload)
    elif action == "scan":
        _notify_daemon("muvyo_scan")
    elif action == "login":
        _notify_daemon("muvyo_login")
    elif action == "test":
        _notify_daemon("muvyo_test")
    elif action == "managelibs":
        _notify_daemon("managelibsselection")
    elif action == "manageserver":
        _notify_daemon("manageserver")
    elif action == "setup_tmdb":
        _notify_daemon("muvyo_setup_tmdb")
    elif action == "settings":
        xbmc.executebuiltin("Addon.OpenSettings(plugin.service.emby-next-gen)")
    else:
        render_root()


if __name__ == "__main__":
    main()
