# -*- coding: utf-8 -*-
"""Kodi UI workflows and context actions powered by Muvyo MCP and Vyo."""

import json
import threading
import urllib.parse
import uuid

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from . import ADDON_ID, tmdb_helper
from .mcp_client import (
    MuvyoMcpClient,
    MuvyoMcpError,
    derive_mcp_endpoint_from_server,
    discover_vyo_server_url,
    normalize_muvyo_url,
    provision_named_key,
    resolve_admin_api_base,
)


def _addon():
    return xbmcaddon.Addon(ADDON_ID)


def _notify(title, msg, icon=xbmcgui.NOTIFICATION_INFO, ms=4000):
    xbmcgui.Dialog().notification(title, msg, icon, ms)


def _log(msg, level=xbmc.LOGINFO):
    xbmc.log(f"VYO.MUVYO: {msg}", level)


def _jsonrpc(method, params=None):
    payload = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        payload["params"] = params
    raw = xbmc.executeJSONRPC(json.dumps(payload))
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data.get("result") or {}
    except Exception:
        return {}


def _first_emby_server_url():
    """Try to read the primary connected Emby/Vyo server URL from Emby-Next-Gen."""
    try:
        from helper import utils

        for srv in (utils.EmbyServers or {}).values():
            server_data = getattr(srv, "ServerData", None) or {}
            url = str(server_data.get("ManualAddress") or server_data.get("ServerUrl") or server_data.get("Server") or "").strip()
            if url:
                return url
    except Exception:
        pass
    return ""


def get_configured_muvyo_url():
    addon = _addon()
    raw = (addon.getSetting("muvyo_url") or "").strip()
    if raw:
        base_url, _, _ = normalize_muvyo_url(raw)
        if base_url:
            return base_url
    ep = (addon.getSetting("muvyo_endpoint") or "").strip()
    if ep:
        base_url, _, _ = normalize_muvyo_url(ep)
        if base_url:
            return base_url
    srv_url = _first_emby_server_url()
    if srv_url:
        ep2 = derive_mcp_endpoint_from_server(srv_url)
        if ep2:
            base_url, _, _ = normalize_muvyo_url(ep2)
            return base_url
    return ""


def get_configured_endpoint():
    addon = _addon()
    ep = (addon.getSetting("muvyo_endpoint") or "").strip()
    if ep:
        return ep
    base_url = get_configured_muvyo_url()
    if base_url:
        _, _, derived_ep = normalize_muvyo_url(base_url)
        return derived_ep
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
                "尚未配置 Muvyo 登录凭据。\n是否现在一键登录 Muvyo 并自动绑定 Vyo 媒体库？",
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


def _play_from_local_kodi_library(media_type, tmdb_id, title="", season=None, episode=None):
    """Look up a TMDB ID in Kodi's local synced video library and play/return match."""
    if not tmdb_id:
        return False
    tmdb_str = str(tmdb_id).strip()
    if media_type == "movie":
        res = _jsonrpc("VideoLibrary.GetMovies", {"properties": ["title", "uniqueid", "year"]})
        for mv in res.get("movies") or []:
            uids = mv.get("uniqueid") or {}
            if str(uids.get("tmdb") or "").strip() == tmdb_str:
                _jsonrpc("Player.Open", {"item": {"movieid": mv["movieid"]}})
                return True
        return False

    res = _jsonrpc("VideoLibrary.GetTVShows", {"properties": ["title", "uniqueid"]})
    matched_show_id = None
    for show in res.get("tvshows") or []:
        uids = show.get("uniqueid") or {}
        if str(uids.get("tmdb") or "").strip() == tmdb_str:
            matched_show_id = show.get("tvshowid")
            break
    if not matched_show_id:
        return False

    if season and episode and str(season).isdigit() and str(episode).isdigit():
        ep_res = _jsonrpc(
            "VideoLibrary.GetEpisodes",
            {"tvshowid": int(matched_show_id), "season": int(season), "properties": ["episode", "season"]},
        )
        for ep in ep_res.get("episodes") or []:
            if int(ep.get("episode") or -1) == int(episode):
                _jsonrpc("Player.Open", {"item": {"episodeid": ep["episodeid"]}})
                return True
        return False

    return f"IN_KODI_SHOW:{matched_show_id}"


def _find_on_vyo_server(media_type, tmdb_id, title="", season=None, episode=None):
    """Query connected Vyo/Emby servers for an item matching TMDB ID."""
    if not tmdb_id and not title:
        return None
    try:
        from helper import utils

        emby_type = "Movie" if media_type == "movie" else "Series"
        tmdb_str = str(tmdb_id).strip() if tmdb_id else ""
        for srv in list((utils.EmbyServers or {}).values()):
            user_id = srv.ServerData.get("UserId")
            if not user_id:
                continue
            params = {
                "Recursive": True,
                "IncludeItemTypes": emby_type,
                "Fields": "ProviderIds",
                "Limit": 20,
            }
            if tmdb_str:
                params["AnyProviderIdEquals"] = f"tmdb.{tmdb_str}"
            elif title:
                params["SearchTerm"] = title

            _, _, payload = srv.http.request("GET", f"Users/{user_id}/Items", params, {}, False, "", None, "")
            items = payload.get("Items") if isinstance(payload, dict) else []
            matched = None
            for it in items or []:
                pids = it.get("ProviderIds") or {}
                item_tmdb = str(pids.get("Tmdb") or pids.get("tmdb") or "").strip()
                if tmdb_str:
                    if item_tmdb == tmdb_str or (len(items) == 1 and not item_tmdb):
                        matched = it
                        break
                elif title and (it.get("Name") or "").strip().lower() == title.strip().lower():
                    matched = it
                    break

            if not matched and tmdb_str and title:
                params.pop("AnyProviderIdEquals", None)
                params["SearchTerm"] = title
                _, _, payload = srv.http.request("GET", f"Users/{user_id}/Items", params, {}, False, "", None, "")
                for it in (payload.get("Items") if isinstance(payload, dict) else []) or []:
                    pids = it.get("ProviderIds") or {}
                    if str(pids.get("Tmdb") or pids.get("tmdb") or "").strip() == tmdb_str:
                        matched = it
                        break

            if not matched:
                continue

            item_id = matched.get("Id")
            if media_type == "tv" and season and episode and str(season).isdigit() and str(episode).isdigit():
                ep_params = {
                    "UserId": user_id,
                    "Season": int(season),
                    "Fields": "IndexNumber,ParentIndexNumber",
                }
                _, _, ep_payload = srv.http.request("GET", f"Shows/{item_id}/Episodes", ep_params, {}, False, "", None, "")
                for ep_item in (ep_payload.get("Items") if isinstance(ep_payload, dict) else []) or []:
                    if int(ep_item.get("IndexNumber") or -1) == int(episode):
                        return {"server": srv, "item_id": ep_item["Id"], "is_playable": True}
                return {"server": srv, "item_id": item_id, "is_playable": False}

            return {"server": srv, "item_id": item_id, "is_playable": media_type == "movie"}
    except Exception as err:
        _log(f"_find_on_vyo_server error: {err}", xbmc.LOGWARNING)
    return None


def _play_vyo_match(match):
    if not match or not match.get("is_playable"):
        return False
    try:
        from helper import playerops

        srv = match["server"]
        playerops.PlayEmby(True, (match["item_id"],), "PlayNow", -1, -1, srv.ServerData, srv.API, 0)
        trigger_emby_incremental_sync()
        return True
    except Exception as err:
        _log(f"_play_vyo_match error: {err}", xbmc.LOGWARNING)
        return False


def _find_on_vyo_server_and_play(media_type, tmdb_id, title="", season=None, episode=None):
    match = _find_on_vyo_server(media_type, tmdb_id, title=title, season=season, episode=episode)
    if match and match.get("is_playable"):
        return _play_vyo_match(match)
    return False


def start_ingestion_tracker(
    client,
    title,
    subscription_id=None,
    tmdb_id=None,
    media_type=None,
    season=None,
    episode=None,
    auto_play_prompt=False,
):
    """Poll Muvyo trace_ingestion in background, sync Kodi, and optionally prompt playback."""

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
                    if auto_play_prompt and tmdb_id and not xbmc.Player().isPlayingVideo():
                        if monitor.waitForAbort(3):
                            return
                        if xbmcgui.Dialog().yesno(
                            "Vyo 入库完成",
                            f"《{title}》已完成入库，是否立即开始播放？",
                            autoclose=20000,
                        ):
                            played = _play_from_local_kodi_library(
                                media_type or "movie",
                                tmdb_id,
                                title=title,
                                season=season,
                                episode=episode,
                            )
                            if played is not True:
                                _find_on_vyo_server_and_play(
                                    media_type or "movie",
                                    tmdb_id,
                                    title=title,
                                    season=season,
                                    episode=episode,
                                )
                    return
            except Exception as err:
                _log(f"trace_ingestion poll error: {err}", xbmc.LOGWARNING)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()


def connect_vyo_media_server(vyo_url, username, password):
    """Connect and register Muvyo's built-in Vyo Emby-compatible media server inside service.py."""
    try:
        from emby import emby as emby_mod
        from helper import utils

        vyo_url = (vyo_url or "").strip().rstrip("/")
        if not vyo_url:
            return {"ok": False, "message": "未提供 Vyo 媒体服务地址"}

        utils.set_settings_bool("WizardCompleted", True)
        if not utils.MinimumSetup:
            utils.set_settings("MinimumSetup", utils.MinimumVersion)

        srv = emby_mod.EmbyServer(None)
        srv.ServerData["DeviceId"] = str(uuid.uuid4())
        srv.ServerData["ManualAddress"] = vyo_url
        srv.ServerData["UserName"] = (username or "").strip()

        is_valid, _ = srv.TestConnections()
        if not is_valid:
            return {"ok": False, "message": f"无法连接 Vyo 媒体服务：{vyo_url}"}

        server_id = srv.ServerData.get("ServerId") or ""
        if server_id:
            existing_cfg = f"{utils.FolderAddonUserdata}servers_{server_id}.json"
            if xbmcvfs.exists(existing_cfg):
                try:
                    old_raw = utils.readFileString(existing_cfg)
                    if old_raw:
                        old_data = json.loads(old_raw)
                        if old_data.get("DeviceId"):
                            srv.ServerData["DeviceId"] = old_data["DeviceId"]
                except Exception:
                    pass

        if not srv.ServerLogin(password or ""):
            return {"ok": False, "message": "Vyo 媒体服务用户名或密码校验失败"}

        if not srv.ServerHandshake():
            return {"ok": False, "message": "Vyo 媒体服务会话握手失败"}

        srv.save_credentials()
        utils.EmbyServers[srv.ServerData["ServerId"]] = srv
        utils.EmbyServersBan.discard(srv.ServerData["ServerId"])
        if srv.ServerData["ServerId"] not in utils.EmbyServerIds:
            utils.EmbyServerIds.append(srv.ServerData["ServerId"])

        # Refresh views first so we can report library count immediately
        try:
            srv.Views.update_views()
        except Exception as err:
            _log(f"initial update_views warning: {err}", xbmc.LOGWARNING)

        lib_count = len(srv.Views.ViewItems)
        # Keep Firstrun=True so KodiStartSync opens AddLibrarySelection for the user
        srv.Firstrun = True
        srv.start()

        return {
            "ok": True,
            "server_id": srv.ServerData["ServerId"],
            "server_name": srv.ServerData.get("ServerName") or "Vyo",
            "vyo_url": vyo_url,
            "libraries_count": lib_count,
        }
    except Exception as err:
        _log(f"connect_vyo_media_server error: {err}", xbmc.LOGERROR)
        return {"ok": False, "message": f"绑定 Vyo 媒体服务异常：{err}"}


def action_login():
    """Unified single sign-on: mint 'Vyo Kodi' MCP Key AND bind Vyo media server in one step."""
    dlg = xbmcgui.Dialog()
    addon = _addon()

    default_url = get_configured_muvyo_url() or "http://"
    raw_input = dlg.input("Muvyo 服务地址（例如 http://IP:7811）", defaultt=default_url)
    if not raw_input or not raw_input.strip():
        return False

    muvyo_base_url, admin_base, default_mcp_ep = normalize_muvyo_url(raw_input.strip())
    if not admin_base:
        dlg.ok("地址无效", "无法解析 Muvyo 地址，请输入例如 http://IP:7811 或 IP:7811")
        return False

    username = dlg.input("Vyo / Muvyo 用户名", defaultt=(addon.getSetting("muvyo_username") or ""))
    if username is None or not username.strip():
        return False
    username = username.strip()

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

    final_endpoint = res.get("endpoint") or default_mcp_ep
    addon.setSetting("muvyo_url", muvyo_base_url)
    addon.setSetting("muvyo_endpoint", final_endpoint)
    addon.setSetting("muvyo_api_key", res["api_key"])
    addon.setSetting("muvyo_key_id", res.get("key_id") or "")
    addon.setSetting("muvyo_username", username)

    # Auto-discover and bind Vyo Emby-compatible media server using the same credentials
    client = MuvyoMcpClient(final_endpoint, res["api_key"])
    custom_vyo_url = (addon.getSetting("muvyo_vyo_url") or "").strip()
    _notify("Vyo", "正在自动发现并连接 Vyo 媒体服务…", ms=2500)
    vyo_url, _ = discover_vyo_server_url(muvyo_base_url, custom_vyo_url=custom_vyo_url, mcp_client=client)

    if vyo_url:
        vyo_res = connect_vyo_media_server(vyo_url, username, password)
        if vyo_res.get("ok"):
            _notify(
                "Vyo 登录并绑定成功",
                f"已连接 {vyo_res['server_name']}（共 {vyo_res['libraries_count']} 个媒体库），请选择要同步的媒体库",
                ms=5000,
            )
        else:
            dlg.ok(
                "MCP 登录成功，但 Vyo 媒体服务连接失败",
                f"Muvyo MCP 已成功连接并签发专属 Key。\n"
                f"但连接 Vyo 媒体服务（{vyo_url}）失败：{vyo_res.get('message')}\n\n"
                f"可在插件设置「Vyo 媒体服务地址」中手动指定端口后重新登录。",
            )
    else:
        dlg.ok(
            "MCP 登录成功，未自动发现 Vyo 媒体服务",
            "Muvyo MCP 已成功连接并签发专属 Key。\n"
            "但在同主机 7810 / 8096 端口未检测到 Vyo 媒体服务。\n"
            "请在插件设置「Vyo 媒体服务地址」中填写地址后重试。",
        )

    if (addon.getSetting("muvyo_tmdb_integration") or "true").lower() == "true":
        tmdb_helper.ensure_tmdb_helper_integration(force_default=False, silent=True)
    return True


def action_test_connection():
    client = get_client(prompt_if_missing=True)
    if not client:
        return
    dlg = xbmcgui.Dialog()
    lines = []
    try:
        info = client.test_connection()
        targets = info.get("targets") or []
        target_lines = [f"- {t['name']} ({t['storage']}: {t['target_path']})" for t in targets[:6]]
        lines.append(f"Muvyo MCP：正常（{info['server_name']} {info['server_version']}）")
        lines.append(f"MCP 地址：{client.endpoint_url}")
        lines.append(f"可用转存目录：{len(targets)} 个")
        if target_lines:
            lines.extend(target_lines)
    except Exception as err:
        lines.append(f"Muvyo MCP：失败（{err}）")

    lines.append("")
    try:
        from helper import utils

        servers = list((utils.EmbyServers or {}).values())
        if servers:
            for srv in servers:
                sd = srv.ServerData or {}
                s_name = sd.get("ServerName") or "Vyo"
                s_url = sd.get("ManualAddress") or sd.get("ServerUrl") or ""
                total_views = len(getattr(srv.Views, "ViewItems", {}) or {})
                synced_libs = len(getattr(srv.library, "LibrarySyncedNames", {}) or {})
                state = "在线" if getattr(srv, "Online", False) else "离线"
                lines.append(f"Vyo 媒体服务：{s_name}（{state}）")
                lines.append(f"媒体服务地址：{s_url}")
                lines.append(f"媒体库状态：已同步 {synced_libs} / 共 {total_views} 个")
        else:
            lines.append("Vyo 媒体服务：未绑定（请执行一键登录 Muvyo 并绑定 Vyo 媒体库）")
    except Exception:
        lines.append("Vyo 媒体服务：无法从当前进程读取实时状态，请从插件设置触发测试。")

    dlg.ok("Muvyo 与 Vyo 连接状态", "\n".join(lines))


def _transfer_picked_resource(
    client,
    title,
    picked,
    reason_prefix="Vyo Kodi",
    tmdb_id=None,
    media_type=None,
    season=None,
    episode=None,
    auto_play_prompt=False,
):
    dlg = xbmcgui.Dialog()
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
    start_ingestion_tracker(
        client,
        title,
        tmdb_id=tmdb_id,
        media_type=media_type,
        season=season,
        episode=episode,
        auto_play_prompt=auto_play_prompt,
    )
    return True


def _format_resource_label(r):
    pan = r["pan_type"] or "网盘"
    res = r["resolution"] or ""
    hdr = r["hdr"] or ""
    size = r["size"] or ""
    ok_badge = "[已验] " if r["verified"] else ""
    pts = f" ({r['unlock_points']}分)" if r["unlock_points"] > 0 else ""
    meta = " | ".join([x for x in (pan, res, hdr, size) if x])
    return f"{ok_badge}{r['title'] or r['content'][:40]}  [{meta}]{pts}"


def _pick_and_transfer_resource(
    client,
    title,
    resources,
    reason_prefix="Vyo Kodi",
    tmdb_id=None,
    media_type=None,
    season=None,
    episode=None,
    auto_play_prompt=False,
):
    dlg = xbmcgui.Dialog()
    if not resources:
        dlg.ok("未找到资源", f"没有找到《{title}》的可用网盘资源。")
        return False

    capped = resources[:25]
    labels = [_format_resource_label(r) for r in capped]
    idx = dlg.select(f"选择转存资源：{title}", labels)
    if idx < 0:
        return False

    return _transfer_picked_resource(
        client,
        title,
        capped[idx],
        reason_prefix=reason_prefix,
        tmdb_id=tmdb_id,
        media_type=media_type,
        season=season,
        episode=episode,
        auto_play_prompt=auto_play_prompt,
    )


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
                score = f" 评分 {item['vote_average']:.1f}" if item.get("vote_average") else ""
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
                            f"《{chosen_title}》已经在你的媒体库中。\n是否仍要继续搜索网盘资源（用于洗版 / 补全）？",
                        ):
                            return
                except Exception:
                    pass

        _notify("Vyo 搜资源", f"正在全网检索《{chosen_title}》网盘资源…", ms=4000)
        resources = client.search_resources(chosen_title, media_type=chosen_type, tmdb_id=chosen_tmdb_id)
        _pick_and_transfer_resource(
            client,
            chosen_title,
            resources,
            reason_prefix="Vyo Kodi 全网搜片转存",
            tmdb_id=chosen_tmdb_id,
            media_type=chosen_type,
            auto_play_prompt=bool(chosen_tmdb_id),
        )
    except MuvyoMcpError as err:
        dlg.ok("Vyo 搜片失败", str(err))
    except Exception as err:
        _log(f"search_and_transfer error: {err}", xbmc.LOGERROR)
        dlg.ok("Vyo 搜片异常", str(err))


def action_tmdb_play_or_ingest(
    media_type="movie",
    tmdb_id="",
    title="",
    original_title="",
    year="",
    season="",
    episode="",
    force_search=False,
    **_extra,
):
    """Unified entry for TMDb Helper / Arctic Fuse 3 playback and context search."""
    xbmc.executebuiltin("Dialog.Close(busydialog,true)")
    dlg = xbmcgui.Dialog()

    raw_mt = str(media_type or "movie").strip().lower()
    norm_type = "tv" if raw_mt in ("tv", "tvshow", "series", "season", "episode") else "movie"
    norm_tmdb = int(str(tmdb_id).strip()) if str(tmdb_id or "").strip().isdigit() else None
    norm_title = urllib.parse.unquote_plus(str(title or "")).strip()
    norm_orig = urllib.parse.unquote_plus(str(original_title or "")).strip()
    norm_year = str(year or "").strip()
    norm_season = str(season or "").strip()
    norm_ep = str(episode or "").strip()
    display_title = norm_title or norm_orig or (f"TMDB:{norm_tmdb}" if norm_tmdb else "")
    do_force = str(force_search).lower() in ("1", "true", "yes") or force_search is True

    if not do_force and norm_tmdb:
        local_hit = _play_from_local_kodi_library(
            norm_type,
            norm_tmdb,
            title=norm_title,
            season=norm_season,
            episode=norm_ep,
        )
        if local_hit is True:
            return
        if isinstance(local_hit, str) and local_hit.startswith("IN_KODI_SHOW:"):
            show_id = local_hit.split(":", 1)[1]
            choice = dlg.select(
                display_title,
                [
                    "直接打开本地媒体库剧集详情",
                    "通过 Muvyo 搜索网盘资源（洗版 / 补全）",
                    "加入 Muvyo 自动追更订阅",
                ],
            )
            if choice == 0:
                xbmc.executebuiltin(f"ActivateWindow(Videos,videodb://tvshows/titles/{show_id}/,return)")
                return
            if choice == 2:
                client = get_client(prompt_if_missing=True)
                if not client:
                    return
                try:
                    sub_season = int(norm_season) if norm_season.isdigit() and int(norm_season) > 0 else 1
                    res = client.propose_subscription(
                        title=norm_title or norm_orig,
                        media_type="tv",
                        tmdb_id=norm_tmdb,
                        year=norm_year,
                        season=sub_season,
                    )
                    _notify("Vyo 订阅已创建", res.get("message") or f"已订阅《{display_title}》", ms=4500)
                    start_ingestion_tracker(
                        client,
                        norm_title or norm_orig,
                        tmdb_id=norm_tmdb,
                        media_type="tv",
                        season=norm_season,
                        episode=norm_ep,
                        auto_play_prompt=True,
                    )
                except Exception as err:
                    dlg.ok("创建订阅失败", str(err))
                return
            if choice < 0:
                return

    client = get_client(prompt_if_missing=True)
    if not client:
        return

    if not do_force and norm_tmdb:
        vyo_match = _find_on_vyo_server(
            norm_type,
            norm_tmdb,
            title=norm_title or norm_orig,
            season=norm_season,
            episode=norm_ep,
        )
        if vyo_match:
            options = []
            if vyo_match.get("is_playable"):
                options.append("立即从 Vyo 直接播放（同时同步至本地库）")
            options.append("继续在 Muvyo 全网搜网盘资源（洗版 / 补全）")
            options.append("加入 Muvyo 自动追更订阅")
            choice = dlg.select(f"已在 Vyo 媒体库中：{display_title}", options)
            if choice < 0:
                return
            picked_label = options[choice]
            if picked_label.startswith("立即从 Vyo"):
                if _play_vyo_match(vyo_match):
                    return
            elif picked_label.startswith("加入 Muvyo"):
                try:
                    sub_season = int(norm_season) if norm_season.isdigit() and int(norm_season) > 0 else 1
                    res = client.propose_subscription(
                        title=norm_title or norm_orig,
                        media_type=norm_type,
                        tmdb_id=norm_tmdb,
                        year=norm_year,
                        season=sub_season,
                    )
                    _notify("Vyo 订阅已创建", res.get("message") or f"已订阅《{display_title}》", ms=4500)
                    start_ingestion_tracker(
                        client,
                        norm_title or norm_orig,
                        tmdb_id=norm_tmdb,
                        media_type=norm_type,
                        season=norm_season,
                        episode=norm_ep,
                        auto_play_prompt=True,
                    )
                except Exception as err:
                    dlg.ok("创建订阅失败", str(err))
                return
        else:
            try:
                chk = client.check_in_library(tmdb_id=norm_tmdb, title=norm_title or norm_orig)
                if chk.get("in_library"):
                    trigger_emby_incremental_sync()
                    _notify("Vyo 媒体库", f"《{display_title}》已在服务端，正在触发同步", ms=4000)
            except Exception:
                pass

    try:
        search_key = norm_title or norm_orig
        if not search_key:
            action_search_and_transfer("")
            return

        _notify("Vyo 找资源", f"正在全网检索《{search_key}》…", ms=3500)
        resources = client.search_resources(search_key, media_type=norm_type, tmdb_id=norm_tmdb)
        if not resources and norm_orig and norm_orig.lower() != search_key.lower():
            resources = client.search_resources(norm_orig, media_type=norm_type, tmdb_id=norm_tmdb)

        capped = resources[:25]
        season_suffix = f" 第 {norm_season} 季" if norm_type == "tv" and norm_season.isdigit() and int(norm_season) > 0 else ""
        options = [f"[加入 Muvyo 自动订阅追更] 《{display_title}》{season_suffix}"]
        options.extend([_format_resource_label(r) for r in capped])
        options.append("[手动修改关键词重新搜索]")

        idx = dlg.select(f"Vyo 资源与订阅：{display_title}", options)
        if idx < 0:
            return
        if idx == 0:
            sub_season = int(norm_season) if norm_season.isdigit() and int(norm_season) > 0 else 1
            res = client.propose_subscription(
                title=search_key,
                media_type=norm_type,
                tmdb_id=norm_tmdb,
                year=norm_year,
                season=sub_season,
            )
            _notify("Vyo 订阅已创建", res.get("message") or f"已订阅《{display_title}》", ms=4500)
            start_ingestion_tracker(
                client,
                search_key,
                tmdb_id=norm_tmdb,
                media_type=norm_type,
                season=norm_season,
                episode=norm_ep,
                auto_play_prompt=True,
            )
        elif idx <= len(capped):
            _transfer_picked_resource(
                client,
                search_key,
                capped[idx - 1],
                reason_prefix="Vyo Kodi TMDB 联动转存",
                tmdb_id=norm_tmdb,
                media_type=norm_type,
                season=norm_season,
                episode=norm_ep,
                auto_play_prompt=True,
            )
        else:
            action_search_and_transfer(search_key)
    except MuvyoMcpError as err:
        dlg.ok("Vyo 找资源失败", str(err))
    except Exception as err:
        _log(f"action_tmdb_play_or_ingest error: {err}", xbmc.LOGERROR)
        dlg.ok("Vyo 联动异常", str(err))


def _parse_url_query_params(*urls):
    merged = {}
    for raw in urls:
        text = str(raw or "").strip()
        if "?" not in text:
            continue
        _, _, qs = text.partition("?")
        for k, v in urllib.parse.parse_qsl(qs, keep_blank_values=False):
            if k not in merged and v:
                merged[k] = v
    return merged


def _current_listitem_meta_full():
    dbtype = (xbmc.getInfoLabel("ListItem.DBTYPE") or "").strip().lower()
    prop_tmdb_type = (xbmc.getInfoLabel("ListItem.Property(tmdb_type)") or "").strip().lower()
    raw_kind = dbtype or prop_tmdb_type

    url_params = _parse_url_query_params(
        xbmc.getInfoLabel("ListItem.FileNameAndPath"),
        xbmc.getInfoLabel("ListItem.Path"),
        xbmc.getInfoLabel("ListItem.FolderPath"),
    )
    if not raw_kind and url_params.get("tmdb_type"):
        raw_kind = str(url_params["tmdb_type"]).strip().lower()

    show_title = (xbmc.getInfoLabel("ListItem.TVShowTitle") or "").strip()
    item_title = (xbmc.getInfoLabel("ListItem.Title") or "").strip()
    orig_title = (xbmc.getInfoLabel("ListItem.OriginalTitle") or "").strip()
    label = (xbmc.getInfoLabel("ListItem.Label") or "").strip()

    if raw_kind in ("episode", "season") and show_title:
        title = show_title
    else:
        title = item_title or label or show_title

    year = (xbmc.getInfoLabel("ListItem.Year") or "").strip() or str(url_params.get("year") or "").strip()
    season = (xbmc.getInfoLabel("ListItem.Season") or "").strip() or str(url_params.get("season") or "").strip()
    episode = (xbmc.getInfoLabel("ListItem.Episode") or "").strip() or str(url_params.get("episode") or "").strip()

    if raw_kind in ("episode", "season"):
        candidates = [
            xbmc.getInfoLabel("ListItem.UniqueID(tvshow.tmdb)"),
            url_params.get("tmdb_id"),
            xbmc.getInfoLabel("ListItem.Property(tvshow.tmdb_id)"),
            xbmc.getInfoLabel("ListItem.Property(tmdb_id)"),
            xbmc.getInfoLabel("ListItem.UniqueID(tmdb)"),
        ]
    else:
        candidates = [
            xbmc.getInfoLabel("ListItem.UniqueID(tmdb)"),
            xbmc.getInfoLabel("ListItem.Property(tmdb_id)"),
            url_params.get("tmdb_id"),
            xbmc.getInfoLabel("ListItem.UniqueID(tvshow.tmdb)"),
        ]

    tmdb_id = None
    for cand in candidates:
        c = str(cand or "").strip()
        if c.isdigit() and int(c) > 0:
            tmdb_id = int(c)
            break

    if raw_kind in ("tv", "tvshow", "season", "episode", "series"):
        media_type = "tv"
    elif raw_kind == "movie":
        media_type = "movie"
    else:
        media_type = None

    return title, orig_title, media_type, tmdb_id, year, season, episode


def _current_listitem_meta():
    title, _, media_type, tmdb_id, _, _, _ = _current_listitem_meta_full()
    return title, media_type, tmdb_id


def action_context_find_or_subscribe():
    """Context menu: find cloud resources, transfer, or subscribe for current item."""
    title, orig_title, media_type, tmdb_id, year, season, episode = _current_listitem_meta_full()
    if media_type is None and tmdb_id is None:
        action_search_and_transfer(title or orig_title)
        return
    action_tmdb_play_or_ingest(
        media_type=media_type or "movie",
        tmdb_id=tmdb_id or "",
        title=title,
        original_title=orig_title,
        year=year,
        season=season,
        episode=episode,
        force_search=True,
    )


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
        _pick_and_transfer_resource(
            client,
            title,
            resources,
            reason_prefix="Vyo Kodi 洗版升级",
            tmdb_id=tmdb_id,
            media_type=media_type,
        )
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
