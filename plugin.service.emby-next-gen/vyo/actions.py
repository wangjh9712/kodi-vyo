# -*- coding: utf-8 -*-
"""Kodi UI workflows and context actions powered by Muvyo MCP."""

import threading
import xbmc
import xbmcaddon
import xbmcgui

from . import ADDON_ID
from .mcp_client import (
    MuvyoMcpClient,
    MuvyoMcpError,
    derive_mcp_endpoint_from_server,
    provision_named_key,
    resolve_admin_api_base,
)


def _addon():
    return xbmcaddon.Addon(ADDON_ID)


def _notify(title, msg, icon=xbmcgui.NOTIFICATION_INFO, ms=4000):
    xbmcgui.Dialog().notification(title, msg, icon, ms)


def _log(msg, level=xbmc.LOGINFO):
    xbmc.log(f"VYO.MUVYO: {msg}", level)


def _first_emby_server_url():
    """Try to read the primary connected Emby/Vyo server URL from Emby-Next-Gen."""
    try:
        from helper import utils

        for srv in (utils.EmbyServers or {}).values():
            server_data = getattr(srv, "ServerData", None) or {}
            url = str(server_data.get("Server") or "").strip()
            if url:
                return url
    except Exception:
        pass
    return ""


def get_configured_endpoint():
    addon = _addon()
    ep = (addon.getSetting("muvyo_endpoint") or "").strip()
    if ep:
        return ep
    srv_url = _first_emby_server_url()
    if srv_url:
        return derive_mcp_endpoint_from_server(srv_url)
    return ""


def get_client(prompt_if_missing=True):
    addon = _addon()
    endpoint = get_configured_endpoint()
    api_key = (addon.getSetting("muvyo_api_key") or "").strip()
    if not endpoint or not api_key:
        if prompt_if_missing:
            dlg = xbmcgui.Dialog()
            if dlg.yesno(
                "Vyo / Muvyo 未登录",
                "尚未配置 Muvyo MCP 凭据。\n是否现在使用 Vyo 账号一键登录并自动签发专属 Key？",
            ):
                if action_login():
                    endpoint = get_configured_endpoint()
                    api_key = (_addon().getSetting("muvyo_api_key") or "").strip()
                else:
                    return None
            else:
                return None
        else:
            return None
    if not endpoint or not api_key:
        return None
    return MuvyoMcpClient(endpoint, api_key)


def trigger_emby_incremental_sync():
    """Best-effort incremental sync in Emby-for-Kodi-Next-Gen."""
    try:
        from helper import utils

        for srv in (utils.EmbyServers or {}).values():
            lib = getattr(srv, "library", None)
            if lib and hasattr(lib, "RunJobs"):
                utils.start_thread(lib.RunJobs, (True,))
        xbmc.executebuiltin("Container.Refresh")
    except Exception as err:
        _log(f"incremental sync fallback error: {err}", xbmc.LOGWARNING)


def start_ingestion_tracker(client, title, subscription_id=None):
    """Poll Muvyo trace_ingestion in background and notify + sync Kodi on completion."""

    def _worker():
        monitor = xbmc.Monitor()
        last_stage = ""
        auto_sync = (_addon().getSetting("muvyo_auto_sync") or "true").lower() == "true"
        for _ in range(30):  # up to ~4 minutes
            if monitor.waitForAbort(8):
                return
            try:
                trace = client.trace_ingestion(keyword=title, subscription_id=subscription_id)
                stage = trace.get("stage_label") or ""
                if stage and stage != last_stage:
                    last_stage = stage
                    _notify(f"Vyo 入库进度：{title}", stage, ms=3500)
                if trace.get("completed"):
                    _notify("Vyo 入库完成", f"《{title}》已入库，正在同步 Kodi 媒体库", ms=5000)
                    if auto_sync:
                        try:
                            client.trigger_library_scan("media_library")
                        except Exception:
                            pass
                        trigger_emby_incremental_sync()
                    return
            except Exception as err:
                _log(f"trace_ingestion poll error: {err}", xbmc.LOGWARNING)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()


def action_login():
    """Interactive Vyo/Muvyo login dialog that mints an isolated 'Vyo Kodi' MCP key."""
    dlg = xbmcgui.Dialog()
    addon = _addon()

    default_ep = get_configured_endpoint() or "http://"
    ep_input = dlg.input("Muvyo 服务地址（例如 http://IP:7811/api/v1/mcp）", defaultt=default_ep)
    if not ep_input or not ep_input.strip():
        return False

    admin_base = resolve_admin_api_base(mcp_endpoint_url=ep_input.strip())
    if not admin_base:
        dlg.ok("地址无效", "无法解析 Muvyo 地址，请输入完整的 http://IP:7811/api/v1/mcp")
        return False

    username = dlg.input("Vyo / Muvyo 用户名", defaultt=(addon.getSetting("muvyo_username") or ""))
    if username is None:
        return False
    password = dlg.input("Vyo / Muvyo 密码", option=xbmcgui.ALPHANUM_HIDE_INPUT)
    if password is None:
        return False

    prev_key_id = (addon.getSetting("muvyo_key_id") or "").strip()
    _notify("Vyo", "正在登录 Muvyo 并签发专属 Key…", ms=2500)
    res = provision_named_key(
        admin_api_base=admin_base,
        username=username,
        password=password,
        previous_key_id=prev_key_id,
        preferred_name="Vyo Kodi",
    )

    if res.get("requires_2fa"):
        totp = dlg.input("请输入 2FA 验证码")
        if not totp:
            return False
        res = provision_named_key(
            admin_api_base=admin_base,
            username=username,
            password=password,
            totp_code=totp,
            previous_key_id=prev_key_id,
            preferred_name="Vyo Kodi",
        )

    if not res.get("ok"):
        dlg.ok("Muvyo 登录失败", str(res.get("message") or "未知错误"))
        return False

    addon.setSetting("muvyo_endpoint", res.get("endpoint") or ep_input.strip())
    addon.setSetting("muvyo_api_key", res["api_key"])
    addon.setSetting("muvyo_key_id", res.get("key_id") or "")
    addon.setSetting("muvyo_username", username.strip())
    _notify("Vyo 登录成功", res.get("message") or "已自动签发专属 Key", ms=4500)
    return True


def action_test_connection():
    client = get_client(prompt_if_missing=True)
    if not client:
        return
    dlg = xbmcgui.Dialog()
    try:
        info = client.test_connection()
        targets = info.get("targets") or []
        target_lines = [f"- {t['name']} ({t['storage']}: {t['target_path']})" for t in targets[:6]]
        body = (
            f"服务器：{info['server_name']} {info['server_version']}\n"
            f"MCP 地址：{client.endpoint_url}\n"
            f"可用转存目录（{len(targets)} 个）：\n" + ("\n".join(target_lines) if target_lines else "（默认目录）")
        )
        dlg.ok("Muvyo 连接正常", body)
    except Exception as err:
        dlg.ok("Muvyo 连接失败", str(err))


def _pick_and_transfer_resource(client, title, resources, reason_prefix="Vyo Kodi"):
    dlg = xbmcgui.Dialog()
    if not resources:
        dlg.ok("未找到资源", f"没有找到《{title}》的可用网盘资源。")
        return False

    labels = []
    for r in resources[:25]:
        pan = r["pan_type"] or "网盘"
        res = r["resolution"] or ""
        hdr = r["hdr"] or ""
        size = r["size"] or ""
        ok_badge = "[已验] " if r["verified"] else ""
        pts = f" ({r['unlock_points']}分)" if r["unlock_points"] > 0 else ""
        meta = " | ".join([x for x in (pan, res, hdr, size) if x])
        labels.append(f"{ok_badge}{r['title'] or r['content'][:40]}  [{meta}]{pts}")

    idx = dlg.select(f"选择转存资源：{title}", labels)
    if idx < 0:
        return False

    picked = resources[idx]
    if not picked.get("share_link"):
        dlg.ok("无法转存", "该资源没有直接分享链接（可能需要先在 Muvyo 网页端解锁）。")
        return False

    storage = ""
    target_path = ""
    try:
        targets = client.list_transfer_targets()
        if len(targets) > 1:
            t_labels = [
                f"{'[默认] ' if t['is_default'] else ''}{t['name']} ({t['storage']}: {t['target_path']})"
                for t in targets
            ]
            t_idx = dlg.select("选择转存目标目录", t_labels)
            if t_idx < 0:
                return False
            storage = targets[t_idx]["storage"]
            target_path = targets[t_idx]["target_path"]
        elif len(targets) == 1:
            storage = targets[0]["storage"]
            target_path = targets[0]["target_path"]
    except Exception:
        pass

    _notify("Vyo 转存", f"正在提交《{title}》转存任务…", ms=3000)
    res = client.propose_resource_transfer(
        share_url=picked["share_link"],
        receive_code=picked.get("share_code") or "",
        storage=storage,
        target_path=target_path,
        reason=f"{reason_prefix}：{title}",
    )
    _notify("Vyo 转存已提交", res.get("message") or f"已开始转存《{title}》", ms=4500)
    start_ingestion_tracker(client, title)
    return True


def action_search_and_transfer(initial_query=""):
    """Full-network search -> TMDB pick -> library check -> resource pick -> transfer + track."""
    client = get_client(prompt_if_missing=True)
    if not client:
        return
    dlg = xbmcgui.Dialog()
    query = initial_query.strip() if initial_query else dlg.input("Vyo 全网搜片（输入电影或剧集名称）")
    if not query or not query.strip():
        return
    query = query.strip()

    try:
        _notify("Vyo 搜片", f"正在 TMDB 检索「{query}」…", ms=2500)
        tmdb_items = client.search_tmdb(query)
        chosen_title = query
        chosen_type = None
        chosen_tmdb_id = None

        if tmdb_items:
            labels = []
            for item in tmdb_items[:15]:
                yr = f" ({item['year']})" if item.get("year") else ""
                kind = "剧集" if item["media_type"] == "tv" else "电影"
                score = f" ★{item['vote_average']:.1f}" if item.get("vote_average") else ""
                labels.append(f"[{kind}] {item['title']}{yr}{score}")
            labels.append(f"直接按关键词「{query}」全网搜资源")
            idx = dlg.select(f"选择影片：{query}", labels)
            if idx < 0:
                return
            if idx < len(tmdb_items[:15]):
                picked_tmdb = tmdb_items[idx]
                chosen_title = picked_tmdb["title"]
                chosen_type = picked_tmdb["media_type"]
                chosen_tmdb_id = picked_tmdb["tmdb_id"]
                try:
                    chk = client.check_in_library(tmdb_id=chosen_tmdb_id, title=chosen_title)
                    if chk.get("in_library"):
                        if not dlg.yesno(
                            "已在 Vyo 媒体库中",
                            f"《{chosen_title}》已经在你的媒体库中。\n是否仍要继续搜索网盘资源（用于洗版/补全）？",
                        ):
                            return
                except Exception:
                    pass

        _notify("Vyo 搜资源", f"正在全网检索《{chosen_title}》网盘资源…", ms=4000)
        resources = client.search_resources(chosen_title, media_type=chosen_type, tmdb_id=chosen_tmdb_id)
        _pick_and_transfer_resource(client, chosen_title, resources, reason_prefix="Vyo Kodi 全网搜片转存")
    except MuvyoMcpError as err:
        dlg.ok("Vyo 搜片失败", str(err))
    except Exception as err:
        _log(f"search_and_transfer error: {err}", xbmc.LOGERROR)
        dlg.ok("Vyo 搜片异常", str(err))


def _current_listitem_meta():
    dbtype = (xbmc.getInfoLabel("ListItem.DBTYPE") or "").strip().lower()
    title = (xbmc.getInfoLabel("ListItem.Title") or "").strip()
    show_title = (xbmc.getInfoLabel("ListItem.TVShowTitle") or "").strip()
    if dbtype in ("episode", "season") and show_title:
        title = show_title
    if not title:
        title = (xbmc.getInfoLabel("ListItem.Label") or "").strip()
    tmdb_raw = (xbmc.getInfoLabel("ListItem.UniqueID(tmdb)") or "").strip()
    tmdb_id = int(tmdb_raw) if tmdb_raw.isdigit() else None
    media_type = "tv" if dbtype in ("tvshow", "season", "episode") else ("movie" if dbtype == "movie" else None)
    return title, media_type, tmdb_id


def action_upgrade_current_item():
    """Context menu: search/compare higher-quality resources for current movie/show and transfer."""
    client = get_client(prompt_if_missing=True)
    if not client:
        return
    dlg = xbmcgui.Dialog()
    title, media_type, tmdb_id = _current_listitem_meta()
    if not title:
        dlg.ok("Vyo 洗版升级", "未能识别当前条目名称。")
        return

    try:
        _notify("Vyo 洗版升级", f"正在对比检索《{title}》更高质量资源…", ms=4000)
        try:
            cmp_res = client.compare_resources(title, media_type=media_type, tmdb_id=tmdb_id)
            resources = cmp_res.get("items") or []
        except Exception:
            resources = []
        if not resources:
            resources = client.search_resources(title, media_type=media_type, tmdb_id=tmdb_id)
        _pick_and_transfer_resource(client, title, resources, reason_prefix="Vyo Kodi 洗版升级")
    except Exception as err:
        dlg.ok("Vyo 洗版失败", str(err))


def action_refresh_current_item():
    """Context menu: trigger Muvyo media_library scan + Emby-Next-Gen item refresh."""
    client = get_client(prompt_if_missing=True)
    if not client:
        return
    title, _, _ = _current_listitem_meta()
    try:
        _notify("Vyo 刷新", f"正在触发 Vyo 媒体库扫描（{title or '全部'}）…", ms=3000)
        res = client.trigger_library_scan("media_library")
        _notify("Vyo 刷新已触发", res.get("message") or "已触发扫描", ms=4000)
        trigger_emby_incremental_sync()
    except Exception as err:
        xbmcgui.Dialog().ok("Vyo 刷新失败", str(err))


def action_regen_strm_current_item():
    """Context menu: regenerate STRM via Muvyo."""
    client = get_client(prompt_if_missing=True)
    if not client:
        return
    title, _, _ = _current_listitem_meta()
    dlg = xbmcgui.Dialog()
    if not dlg.yesno("重新生成 STRM", f"确认触发 Muvyo 重新生成 STRM 并刷新媒体库吗？\n当前条目：{title or '全部'}"):
        return
    try:
        _notify("Vyo STRM", "正在提交 STRM 重建任务…", ms=3000)
        res = client.regenerate_strm(reason=f"Vyo Kodi 重建 STRM：{title}")
        _notify("Vyo STRM", res.get("message") or "已提交重建任务", ms=4500)
        trigger_emby_incremental_sync()
    except Exception as err:
        dlg.ok("STRM 重建失败", str(err))


def action_diagnose_current_item():
    """Context menu: run Muvyo playback diagnosis for current title."""
    client = get_client(prompt_if_missing=True)
    if not client:
        return
    title, _, _ = _current_listitem_meta()
    dlg = xbmcgui.Dialog()
    try:
        _notify("Vyo 播放诊断", f"正在诊断《{title or '近期播放'}》…", ms=2500)
        diag = client.diagnose_playback(keyword=title or None)
        lines = [
            f"诊断对象：{title or '近期全局'}",
            f"采样记录：{diag['sampled']} 条，失败：{diag['failed']} 条",
            "",
            f"摘要：{diag['summary']}",
        ]
        if diag.get("causes"):
            lines.append("\n主要原因：")
            lines.extend([f"- {c}" for c in diag["causes"]])
        if diag.get("latest_failure"):
            lines.append(f"\n最近一次失败：{diag['latest_failure']}")
        dlg.textviewer("Vyo 播放诊断", "\n".join(lines))
    except Exception as err:
        dlg.ok("Vyo 诊断失败", str(err))


def action_trigger_scan():
    client = get_client(prompt_if_missing=True)
    if not client:
        return
    try:
        res = client.trigger_library_scan("media_library")
        _notify("Vyo 媒体库扫描", res.get("message") or "已触发扫描", ms=4000)
        trigger_emby_incremental_sync()
    except Exception as err:
        xbmcgui.Dialog().ok("触发扫描失败", str(err))
