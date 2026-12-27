# -*- coding: utf-8 -*-
"""Video plugin entry point for Vyo / Muvyo inside Emby for Kodi Next Gen."""

import sys
import urllib.parse

import xbmc
import xbmcgui
import xbmcplugin

from vyo import actions

HANDLE = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].lstrip("-").isdigit() else -1
BASE_URL = sys.argv[0] if sys.argv else "plugin://plugin.service.emby-next-gen/"


def _url(action, **kwargs):
    params = {"action": action}
    params.update({k: v for k, v in kwargs.items() if v is not None})
    return f"{BASE_URL}?{urllib.parse.urlencode(params)}"


def _add_dir(label, url, is_folder=True, plot=""):
    li = xbmcgui.ListItem(label=label)
    if plot:
        li.setInfo("video", {"title": label, "plot": plot})
    xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=is_folder)


def render_root():
    xbmcplugin.setContent(HANDLE, "files")
    _add_dir("🔍 全网搜片 & 一键转存入库", _url("search"), is_folder=False, plot="搜索 TMDB 与网盘资源并一键转存入库")
    _add_dir("🎬 今晚看什么（Muvyo 智能推荐）", _url("tonight"), is_folder=True, plot="根据观影偏好推荐今晚可看影片")
    _add_dir("📺 订阅追更管理", _url("subscriptions"), is_folder=True, plot="查看 Muvyo 订阅列表并可触发立即补齐搜索")
    _add_dir("🔄 触发 Vyo 媒体库扫描与同步", _url("scan"), is_folder=False, plot="触发 Muvyo 媒体库扫描并增量同步到 Kodi")
    _add_dir("🔑 登录 Muvyo（自动签发专属 Key）", _url("login"), is_folder=False, plot="使用 Vyo 账号一键签发 Vyo Kodi 专属 MCP Key")
    _add_dir("🩺 测试 Muvyo 连接", _url("test"), is_folder=False, plot="检查 Muvyo MCP 服务连通性与可用转存目录")
    _add_dir("⚙️ 插件设置", _url("settings"), is_folder=False, plot="打开 Vyo for Kodi 设置")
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
            reasons = " · ".join(p.get("reasons") or [])
            label = f"{p['title']}{yr}" + (f"  —  {reasons}" if reasons else "")
            _add_dir(label, _url("search", q=p["title"]), is_folder=False, plot=reasons or p["title"])
        xbmcplugin.endOfDirectory(HANDLE)
    except Exception as err:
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
            _add_dir("（当前暂无订阅）", _url("search"), is_folder=False)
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
            )
        xbmcplugin.endOfDirectory(HANDLE)
    except Exception as err:
        xbmcgui.Dialog().ok("订阅列表获取失败", str(err))
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)


def main():
    qs = sys.argv[2][1:] if len(sys.argv) > 2 and sys.argv[2].startswith("?") else ""
    params = dict(urllib.parse.parse_qsl(qs))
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
                xbmcgui.Dialog().notification("Vyo 订阅补齐", res.get("message") or f"已触发《{title}》搜索", xbmcgui.NOTIFICATION_INFO, 4000)
                actions.start_ingestion_tracker(client, title, subscription_id=sub_id)
            except Exception as err:
                xbmcgui.Dialog().ok("触发订阅搜索失败", str(err))
    elif action == "scan":
        actions.action_trigger_scan()
    elif action == "login":
        actions.action_login()
    elif action == "test":
        actions.action_test_connection()
    elif action == "settings":
        xbmc.executebuiltin("Addon.OpenSettings(plugin.service.emby-next-gen)")
    else:
        render_root()


if __name__ == "__main__":
    main()
