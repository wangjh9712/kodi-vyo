# -*- coding: utf-8 -*-
"""Pure-stdlib Streamable HTTP (2025-06-18) MCP client and Auth Provisioner for Muvyo."""

import ipaddress
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    from . import VYO_VERSION
except ImportError:
    VYO_VERSION = "12.5.5-vyo.4"


class MuvyoMcpError(Exception):
    """Raised when a Muvyo MCP or Admin API call fails."""


def _is_lan_host(hostname):
    host = (hostname or "").strip().strip("[]").lower()
    if not host:
        return False
    if host == "localhost" or host.endswith(".local") or host.endswith(".lan"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        return False


def _open_url(req, timeout=15):
    parsed = urllib.parse.urlparse(req.full_url)
    if _is_lan_host(parsed.hostname):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def normalize_muvyo_url(raw_input):
    """Normalize IP / host:port / full URL into (base_url, admin_api_base, mcp_endpoint)."""
    text = (raw_input or "").strip().rstrip("/")
    if not text:
        return "", "", ""
    if "://" not in text:
        text = f"http://{text}"
    parsed = urllib.parse.urlparse(text)
    if not parsed.hostname:
        return "", "", ""
    scheme = parsed.scheme or "http"
    hostname = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    if parsed.port:
        port_part = f":{parsed.port}"
    elif scheme == "http":
        port_part = ":7811"
    else:
        port_part = ""
    base_url = f"{scheme}://{hostname}{port_part}"
    admin_api_base = f"{base_url}/api/v1"
    mcp_endpoint = f"{admin_api_base}/mcp"
    return base_url, admin_api_base, mcp_endpoint


def resolve_admin_api_base(mcp_endpoint_url="", server_base_url=""):
    """Resolve Muvyo admin API base (e.g. http://<host>:7811/api/v1)."""
    mcp = (mcp_endpoint_url or "").strip().rstrip("/")
    if mcp:
        _, admin_base, _ = normalize_muvyo_url(mcp)
        if admin_base:
            return admin_base

    srv = (server_base_url or "").strip().rstrip("/")
    if srv:
        if "://" not in srv:
            srv = f"http://{srv}"
        parsed = urllib.parse.urlparse(srv)
        if parsed.hostname:
            scheme = parsed.scheme or "http"
            hostname = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
            return f"{scheme}://{hostname}:7811/api/v1"

    return ""


def derive_mcp_endpoint_from_server(server_base_url):
    """Derive default Muvyo MCP URL from an Emby/Vyo server URL."""
    admin_base = resolve_admin_api_base(server_base_url=server_base_url)
    if admin_base:
        return f"{admin_base}/mcp"
    return ""


def _probe_emby_public(base_url, timeout=4):
    """Probe GET <base_url>/system/info/public to verify an Emby/Vyo media server."""
    url = (base_url or "").strip().rstrip("/")
    if not url:
        return False, {}
    if "://" not in url:
        url = f"http://{url}"
    try:
        st, _, raw = _http_json(f"{url}/system/info/public", method="GET", timeout=timeout)
        if 200 <= st < 300 and raw.strip().startswith("{"):
            info = json.loads(raw)
            if isinstance(info, dict) and info.get("Id"):
                return True, info
    except Exception:
        pass
    return False, {}


def discover_vyo_server_url(muvyo_base_url, custom_vyo_url="", mcp_client=None):
    """Discover the Vyo/Emby media server URL from custom override, :7810, MCP tools, or :8096."""
    custom = (custom_vyo_url or "").strip().rstrip("/")
    if custom:
        if "://" not in custom:
            custom = f"http://{custom}"
        ok, info = _probe_emby_public(custom, timeout=5)
        return custom, (info if ok else {})

    base = (muvyo_base_url or "").strip().rstrip("/")
    if not base:
        return "", {}
    if "://" not in base:
        base = f"http://{base}"
    parsed = urllib.parse.urlparse(base)
    if not parsed.hostname:
        return "", {}
    scheme = parsed.scheme or "http"
    hostname = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname

    # Priority 1: built-in Vyo Emby-compatible port on the same host
    cand_7810 = f"{scheme}://{hostname}:7810"
    ok, info = _probe_emby_public(cand_7810, timeout=4)
    if ok:
        return cand_7810, info

    # Priority 2: inspect Muvyo MCP config/servers for custom port or external Emby URL
    candidates = []
    if mcp_client is not None:
        try:
            cfg = mcp_client.call_tool("get_config_section", {"section": "emby"}, timeout=8)
            raw_text = json.dumps(cfg)
            for m in re.findall(r'"(?:port|emby_port|vyo_port|listen_port)"\s*:\s*"?(\d{2,5})"?', raw_text):
                cand = f"{scheme}://{hostname}:{m}"
                if cand not in candidates and cand != cand_7810:
                    candidates.append(cand)
            for m in re.findall(r'https?://[^"\s,}]+', raw_text):
                cand = m.rstrip("/")
                if cand not in candidates and cand != cand_7810:
                    candidates.append(cand)
        except Exception:
            pass
        try:
            servers_data = mcp_client.call_tool("list_media_servers", {}, timeout=8)
            items = servers_data.get("servers") or servers_data.get("items") or []
            for srv in items:
                if isinstance(srv, dict):
                    for key in ("url", "address", "host", "base_url", "server_url"):
                        val = str(srv.get(key) or "").strip().rstrip("/")
                        if val:
                            if "://" not in val:
                                val = f"http://{val}"
                            if val not in candidates and val != cand_7810:
                                candidates.append(val)
        except Exception:
            pass

    for cand in candidates:
        ok, info = _probe_emby_public(cand, timeout=4)
        if ok:
            return cand, info

    # Priority 3: standard Emby default port on the same host
    cand_8096 = f"{scheme}://{hostname}:8096"
    ok, info = _probe_emby_public(cand_8096, timeout=4)
    if ok:
        return cand_8096, info

    return "", {}


def _http_json(url, method="GET", payload=None, headers=None, timeout=15):
    req_headers = {"Accept": "application/json, text/event-stream"}
    if headers:
        req_headers.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with _open_url(req, timeout=timeout) as resp:
            status = resp.status
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            raw = resp.read().decode("utf-8", errors="replace")
            return status, resp_headers, raw
    except urllib.error.HTTPError as err:
        raw = ""
        try:
            raw = err.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        resp_headers = {k.lower(): v for k, v in (err.headers.items() if err.headers else [])}
        return err.code, resp_headers, raw
    except urllib.error.URLError as err:
        raise MuvyoMcpError(f"无法连接 Muvyo 服务：{err.reason}") from err
    except TimeoutError as err:
        raise MuvyoMcpError("连接 Muvyo 超时，请稍后再试") from err


def _pick_unique_key_name(base_name, existing_names):
    existing = {str(n or "").strip().lower() for n in existing_names if str(n or "").strip()}
    base = (base_name or "Muvyo Kodi").strip()
    if base.lower() not in existing:
        return base
    for i in range(2, 100):
        cand = f"{base} #{i}"
        if cand.lower() not in existing:
            return cand
    return f"{base} #{int(time.time()) % 10000}"


def provision_named_key(
    admin_api_base,
    username,
    password,
    totp_code="",
    previous_key_id="",
    preferred_name="Muvyo Kodi",
    scope="full_auto",
):
    """Log into Muvyo Admin API and mint an isolated per-device named MCP key."""
    base = (admin_api_base or "").strip().rstrip("/")
    if not base:
        return {"ok": False, "requires_2fa": False, "message": "缺少 Muvyo 管理地址"}

    # Step 1: check auth status
    auth_enabled = True
    try:
        st, _, raw = _http_json(f"{base}/user-auth/status", timeout=8)
        if st < 400 and raw.strip().startswith("{"):
            body = json.loads(raw)
            if body.get("success") and isinstance(body.get("data"), dict):
                if body["data"].get("auth_enabled") is False:
                    auth_enabled = False
    except Exception:
        pass

    jwt = ""
    if auth_enabled:
        login_payload = {"username": (username or "").strip(), "password": password or ""}
        if (totp_code or "").strip():
            login_payload["totp_code"] = totp_code.strip()
        st, _, raw = _http_json(f"{base}/user-auth/login", method="POST", payload=login_payload, timeout=12)
        try:
            body = json.loads(raw) if raw.strip().startswith("{") else {}
        except Exception:
            body = {}
        if not isinstance(body, dict) or not body:
            return {"ok": False, "requires_2fa": False, "message": f"Muvyo 登录响应无效 (HTTP {st})"}
        code = str(body.get("code") or "")
        data_map = body.get("data") if isinstance(body.get("data"), dict) else {}
        msg = str(body.get("message") or "").strip() or "Muvyo 登录失败"
        if code == "2FA_REQUIRED" or data_map.get("requires_2fa") is True:
            return {"ok": False, "requires_2fa": True, "message": msg}
        jwt = str(data_map.get("access_token") or data_map.get("token") or "").strip()
        if not body.get("success") or not jwt:
            return {"ok": False, "requires_2fa": False, "message": msg}

    auth_headers = {"Authorization": f"Bearer {jwt}"} if jwt else {}

    # Step 2: fetch MCP config (auto-enable mcp_server plugin if needed)
    st, _, raw = _http_json(f"{base}/mcp-admin/config", headers=auth_headers, timeout=10)
    cfg_body = json.loads(raw) if raw.strip().startswith("{") else {}
    if st >= 400 or (isinstance(cfg_body, dict) and cfg_body.get("success") is False):
        try:
            _http_json(f"{base}/plugins/mcp_server", method="PUT", payload={"enabled": True}, headers=auth_headers, timeout=10)
        except Exception:
            pass
        st, _, raw = _http_json(f"{base}/mcp-admin/config", headers=auth_headers, timeout=10)
        cfg_body = json.loads(raw) if raw.strip().startswith("{") else {}

    if st >= 400 or not isinstance(cfg_body, dict):
        msg = cfg_body.get("message") if isinstance(cfg_body, dict) else f"无法读取 Muvyo MCP 配置 (HTTP {st})"
        return {"ok": False, "requires_2fa": False, "message": str(msg)}

    cfg_data = cfg_body.get("data") if isinstance(cfg_body.get("data"), dict) else {}
    client_keys = [k for k in (cfg_data.get("client_keys") or []) if isinstance(k, dict)]

    # Step 3: revoke previous key id if present
    prev_id = (previous_key_id or "").strip()
    if prev_id:
        try:
            _http_json(
                f"{base}/mcp-admin/keys/{urllib.parse.quote(prev_id, safe='')}",
                method="DELETE",
                headers=auth_headers,
                timeout=8,
            )
        except Exception:
            pass
        client_keys = [k for k in client_keys if str(k.get("id") or "").strip() != prev_id]

    # Step 4: mint isolated named key
    key_name = _pick_unique_key_name(preferred_name, [k.get("name") for k in client_keys])
    st, _, raw = _http_json(
        f"{base}/mcp-admin/keys",
        method="POST",
        payload={"name": key_name, "scope": scope},
        headers=auth_headers,
        timeout=10,
    )
    create_body = json.loads(raw) if raw.strip().startswith("{") else {}
    if not isinstance(create_body, dict) or not create_body.get("success"):
        msg = create_body.get("message") if isinstance(create_body, dict) else f"签发 Key 失败 (HTTP {st})"
        return {"ok": False, "requires_2fa": False, "message": str(msg)}

    d = create_body.get("data") if isinstance(create_body.get("data"), dict) else {}
    api_key = str(d.get("api_key") or "").strip()
    if not api_key:
        return {"ok": False, "requires_2fa": False, "message": "Muvyo 未返回有效 MCP Key"}

    key_obj = d.get("key") if isinstance(d.get("key"), dict) else {}
    key_id = str(key_obj.get("id") or "").strip()
    final_name = str(key_obj.get("name") or "").strip() or key_name

    # Always bind MCP endpoint to the scheme/host/port of admin_api_base
    # so external reverse-proxy URLs or 127.0.0.1 returned by the server never break LAN access.
    parsed_base = urllib.parse.urlparse(base)
    base_host = f"[{parsed_base.hostname}]" if parsed_base.hostname and ":" in parsed_base.hostname else (parsed_base.hostname or "")
    base_netloc = f"{base_host}:{parsed_base.port}" if parsed_base.port else base_host
    default_ep_path = f"{parsed_base.path.rstrip('/')}/mcp"
    raw_ep = str(cfg_data.get("endpoint") or "").strip()
    ep_path = default_ep_path
    if raw_ep:
        parsed_ep = urllib.parse.urlparse(raw_ep)
        if parsed_ep.path and parsed_ep.path.rstrip("/").endswith("/mcp"):
            ep_path = parsed_ep.path
    endpoint = f"{parsed_base.scheme}://{base_netloc}{ep_path}"

    # Verify the newly minted key immediately before reporting success
    try:
        verify_client = MuvyoMcpClient(endpoint, api_key)
        verify_client.initialize()
    except Exception as err:
        return {
            "ok": False,
            "requires_2fa": False,
            "message": f"新签发的 MCP Key 验证失败：{err}",
        }

    return {
        "ok": True,
        "requires_2fa": False,
        "api_key": api_key,
        "key_id": key_id,
        "key_name": final_name,
        "endpoint": endpoint,
        "message": f"已自动签发专属 Key：{final_name}",
    }


class MuvyoMcpClient:
    """Native Streamable HTTP (2025-06-18) client for Muvyo MCP."""

    def __init__(self, endpoint_url, api_key):
        self.endpoint_url = (endpoint_url or "").strip()
        self.api_key = (api_key or "").strip()
        self._session_id = ""
        self._next_id = 1
        self._available_tools = None

    @property
    def is_configured(self):
        return bool(self.endpoint_url and self.api_key)

    @staticmethod
    def decode_rpc_payload(raw_text):
        text = (raw_text or "").strip()
        if not text:
            raise MuvyoMcpError("Muvyo 返回空响应")
        if text.startswith("{"):
            decoded = json.loads(text)
            if isinstance(decoded, dict):
                return decoded
        last = None
        for line in text.splitlines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            decoded = json.loads(payload)
            if isinstance(decoded, dict):
                last = decoded
        if last is not None:
            return last
        raise MuvyoMcpError("无法解析 Muvyo MCP 响应")

    @staticmethod
    def extract_structured_content(rpc_resp):
        if isinstance(rpc_resp.get("error"), dict):
            raise MuvyoMcpError(str(rpc_resp["error"].get("message") or "Muvyo MCP 调用错误"))
        result = rpc_resp.get("result")
        if not isinstance(result, dict):
            raise MuvyoMcpError("Muvyo MCP 响应缺少 result 字段")
        if result.get("isError") is True:
            content = result.get("content")
            if isinstance(content, list) and content and isinstance(content[0], dict):
                raise MuvyoMcpError(str(content[0].get("text") or "Muvyo 工具执行失败"))
            raise MuvyoMcpError("Muvyo 工具执行失败")
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            return structured
        content = result.get("content")
        if isinstance(content, list) and content and isinstance(content[0], dict):
            text = str(content[0].get("text") or "")
            if text.strip().startswith("{"):
                try:
                    decoded = json.loads(text)
                    if isinstance(decoded, dict):
                        return decoded
                except Exception:
                    pass
            return {"text": text}
        return {}

    def _rpc(self, method, params, timeout=45):
        if not self.is_configured:
            raise MuvyoMcpError("尚未配置 Muvyo MCP 地址或 Key")
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": method,
            "params": params,
        }
        self._next_id += 1
        status, resp_headers, raw = _http_json(
            self.endpoint_url,
            method="POST",
            payload=payload,
            headers=headers,
            timeout=timeout,
        )
        sid = resp_headers.get("mcp-session-id")
        if sid:
            self._session_id = sid
        if status in (401, 403):
            raise MuvyoMcpError(f"Muvyo MCP Key 无效或无权限（HTTP {status}）")
        if status in (502, 504):
            raise MuvyoMcpError(f"Muvyo 网关超时（HTTP {status}），请重试")
        if status < 200 or status >= 300:
            raise MuvyoMcpError(f"Muvyo 服务响应异常（HTTP {status}）")
        return self.decode_rpc_payload(raw)

    def initialize(self):
        rpc = self._rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "MuvyoKodi", "version": VYO_VERSION},
            },
            timeout=12,
        )
        if isinstance(rpc.get("error"), dict):
            raise MuvyoMcpError(str(rpc["error"].get("message") or "初始化 Muvyo MCP 失败"))
        if self._session_id:
            try:
                _http_json(
                    self.endpoint_url,
                    method="POST",
                    payload={"jsonrpc": "2.0", "method": "notifications/initialized"},
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Mcp-Session-Id": self._session_id,
                    },
                    timeout=5,
                )
            except Exception:
                pass
        return rpc.get("result") if isinstance(rpc.get("result"), dict) else {}

    def call_tool(self, name, arguments=None, timeout=45):
        if not self._session_id:
            self.initialize()
        rpc = self._rpc("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)
        return self.extract_structured_content(rpc)

    def list_tool_names(self):
        if self._available_tools is not None:
            return self._available_tools
        if not self._session_id:
            self.initialize()
        rpc = self._rpc("tools/list", {}, timeout=12)
        names = set()
        result = rpc.get("result")
        if isinstance(result, dict) and isinstance(result.get("tools"), list):
            for t in result["tools"]:
                if isinstance(t, dict) and t.get("name"):
                    names.add(str(t["name"]))
        self._available_tools = names
        return names

    def test_connection(self):
        init = self.initialize()
        info = init.get("serverInfo") if isinstance(init.get("serverInfo"), dict) else {}
        targets = []
        try:
            targets = self.list_transfer_targets()
        except Exception:
            pass
        return {
            "server_name": str(info.get("name") or "Muvyo"),
            "server_version": str(info.get("version") or ""),
            "targets": targets,
        }

    def list_transfer_targets(self):
        data = self.call_tool("list_transfer_targets", {})
        out = []
        for item in data.get("targets") or []:
            if isinstance(item, dict):
                out.append(
                    {
                        "storage": str(item.get("storage") or ""),
                        "name": str(item.get("name") or ""),
                        "type": str(item.get("type") or ""),
                        "target_path": str(item.get("target_path") or ""),
                        "is_default": item.get("is_default") is True,
                    }
                )
        return out

    def search_tmdb(self, query, page=1):
        data = self.call_tool("search_tmdb", {"query": (query or "").strip(), "page": page}, timeout=20)
        out = []
        for entry in data.get("items") or []:
            if not isinstance(entry, dict):
                continue
            tmdb_id = int(entry.get("tmdb_id") or entry.get("id") or 0)
            title = str(entry.get("title") or "").strip()
            if tmdb_id <= 0 or not title:
                continue
            raw_type = str(entry.get("media_type") or "movie").lower()
            media_type = "tv" if raw_type in ("tv", "series") else "movie"
            out.append(
                {
                    "tmdb_id": tmdb_id,
                    "title": title,
                    "original_title": str(entry.get("original_title") or "").strip(),
                    "media_type": media_type,
                    "year": entry.get("year"),
                    "vote_average": entry.get("vote_average"),
                    "overview": str(entry.get("overview") or "").strip(),
                    "poster_url": str(entry.get("poster_url") or "").strip(),
                }
            )
        return out

    def check_in_library(self, tmdb_id=None, title=None):
        args = {}
        if tmdb_id and int(tmdb_id) > 0:
            args["tmdb_id"] = int(tmdb_id)
        if title and str(title).strip():
            args["title"] = str(title).strip()
        data = self.call_tool("check_in_library", args, timeout=15)
        return {
            "in_library": data.get("in_library") is True,
            "items": data.get("items") or [],
            "raw": data,
        }

    @staticmethod
    def _parse_resources(data):
        raw = data.get("items") or data.get("candidates") or data.get("recommendations") or []
        items = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            badges = entry.get("badges") or []
            verified = any(isinstance(b, dict) and str(b.get("tone") or "") == "ok" for b in badges)
            details = entry.get("details") or []

            def detail_val(lbl):
                for d in details:
                    if isinstance(d, dict) and str(d.get("label") or "") == lbl:
                        return str(d.get("value") or "")
                return ""

            res = str(entry.get("resolution") or "").strip() or detail_val("分辨率")
            size = str(entry.get("size") or "").strip() or detail_val("大小")
            pan_type = str(entry.get("pan_type") or entry.get("drive_type") or "").strip()
            tags = [str(t).strip() for t in (entry.get("tags") or []) if str(t or "").strip()]
            items.append(
                {
                    "title": str(entry.get("title") or "").strip(),
                    "content": str(entry.get("content") or "").strip(),
                    "source_label": str(entry.get("source_label") or entry.get("source") or "").strip(),
                    "pan_type": pan_type,
                    "size": size,
                    "resolution": res,
                    "hdr": str(entry.get("hdr") or "").strip(),
                    "tags": tags,
                    "share_link": str(entry.get("share_link") or "").strip(),
                    "share_code": str(entry.get("share_code") or "").strip(),
                    "unlock_points": int(entry.get("unlock_points") or 0),
                    "verified": verified,
                }
            )

        def score(x):
            return (
                (40 if "115" in x["pan_type"].lower() else 0)
                + (20 if x["verified"] else 0)
                + (10 if "4K" in x["resolution"].upper() or "2160" in x["resolution"] else 0)
                + (5 if x["unlock_points"] == 0 else 0)
            )

        items.sort(key=score, reverse=True)
        return items

    def search_resources(self, keyword, media_type=None, tmdb_id=None):
        args = {"keyword": (keyword or "").strip()}
        if media_type:
            args["media_type"] = media_type
        if tmdb_id and int(tmdb_id) > 0:
            args["tmdb_id"] = int(tmdb_id)
        try:
            data = self.call_tool("search_resources", args, timeout=50)
        except MuvyoMcpError as err:
            if "502" not in str(err) and "504" not in str(err):
                raise
            time.sleep(0.6)
            data = self.call_tool("search_resources", args, timeout=50)
        return self._parse_resources(data)

    def compare_resources(self, keyword, media_type=None, tmdb_id=None, max_points=0):
        args = {"keyword": (keyword or "").strip(), "max_points": max_points}
        if media_type:
            args["media_type"] = media_type
        if tmdb_id and int(tmdb_id) > 0:
            args["tmdb_id"] = int(tmdb_id)
        data = self.call_tool("compare_resources", args, timeout=50)
        return {
            "summary": str(data.get("summary") or data.get("comparison") or data.get("message") or "").strip(),
            "items": self._parse_resources(data),
        }

    @staticmethod
    def _parse_action(data, fallback_ok="操作已提交"):
        proposal_id = str(data.get("proposal_id") or "").strip()
        status = str(data.get("status") or "").lower()
        executed = (
            data.get("executed") is True
            or data.get("auto_executed") is True
            or data.get("auto_applied") is True
            or data.get("already_applied") is True
            or status in ("applied", "auto_executed", "executed", "completed", "success")
            or not proposal_id
        )
        msg = str(data.get("message") or data.get("summary") or data.get("text") or fallback_ok).strip()
        return {
            "ok": True,
            "executed": executed,
            "proposal_id": proposal_id,
            "message": msg,
        }

    def confirm_proposal(self, proposal_id, confirm_second=False):
        data = self.call_tool(
            "confirm_proposal",
            {"proposal_id": proposal_id, "confirm_second": confirm_second},
            timeout=30,
        )
        return self._parse_action(data, fallback_ok="已确认执行任务")

    def propose_resource_transfer(self, share_url, receive_code="", storage="", target_path="", reason="Vyo Kodi 用户转存"):
        args = {"share_url": share_url, "reason": reason}
        if receive_code:
            args["receive_code"] = receive_code
        if storage:
            args["storage"] = storage
        if target_path:
            args["target_path"] = target_path
        res = self._parse_action(self.call_tool("propose_resource_transfer", args, timeout=30), "已提交转存任务")
        if not res["executed"] and res["proposal_id"]:
            res = self.confirm_proposal(res["proposal_id"])
        return res

    def trace_ingestion(self, keyword=None, subscription_id=None, season=None):
        args = {}
        if keyword:
            args["keyword"] = str(keyword).strip()
        if subscription_id and int(subscription_id) > 0:
            args["subscription_id"] = int(subscription_id)
        if season and int(season) > 0:
            args["season"] = int(season)
        data = self.call_tool("trace_ingestion", args, timeout=15)
        summary = str(
            data.get("summary") or data.get("message") or data.get("stage") or data.get("text") or "正在追踪入库进度…"
        ).strip()
        status_str = f"{data.get('status') or ''} {data.get('stage') or ''} {summary}".lower()
        completed = data.get("in_library") is True or "已入库" in status_str or "完成" in status_str
        compact = re.sub(r"\s+", " ", summary).strip()
        return {
            "stage_label": (compact[:42] + "…") if len(compact) > 44 else (compact or "正在追踪入库进度…"),
            "completed": completed,
            "raw_summary": summary,
        }

    def trigger_library_scan(self, target="media_library"):
        try:
            if "trigger_scan" in self.list_tool_names():
                data = self.call_tool("trigger_scan", {"target": target, "confirm": True}, timeout=20)
                return self._parse_action(data, "已触发 Vyo 媒体库扫描")
        except Exception:
            pass
        res = self._parse_action(
            self.call_tool("propose_scan_library", {"target": target, "reason": "Vyo Kodi 触发媒体库扫描"}, timeout=20),
            "已触发 Vyo 媒体库扫描",
        )
        if not res["executed"] and res["proposal_id"]:
            res = self.confirm_proposal(res["proposal_id"])
        return res

    def regenerate_strm(self, scan_dir=None, reason="Vyo Kodi 触发 STRM 重建"):
        args = {"reason": reason}
        if scan_dir:
            args["scan_dir"] = scan_dir
        res = self._parse_action(self.call_tool("propose_regenerate_strm", args, timeout=25), "已提交 STRM 重建任务")
        if not res["executed"] and res["proposal_id"]:
            res = self.confirm_proposal(res["proposal_id"])
        return res

    def diagnose_playback(self, keyword=None):
        args = {}
        if keyword:
            args["keyword"] = str(keyword).strip()
        data = self.call_tool("diagnose_playback", args, timeout=20)
        causes = []
        for c in data.get("causes") or []:
            if isinstance(c, dict):
                label = str(c.get("reason") or c.get("cause") or c.get("label") or "").strip()
                cnt = c.get("count")
                if label:
                    causes.append(f"{label} ({cnt}次)" if cnt is not None else label)
            elif str(c or "").strip():
                causes.append(str(c).strip())
        latest = data.get("latest_failure")
        if isinstance(latest, dict):
            latest_str = str(latest.get("reason") or latest.get("message") or latest.get("status") or "").strip()
        else:
            latest_str = str(latest or "").strip()
        return {
            "summary": str(data.get("summary") or "未返回诊断摘要").strip(),
            "sampled": int(data.get("sampled") or 0),
            "failed": int(data.get("failed") or 0),
            "causes": causes,
            "latest_failure": latest_str,
        }

    def recommend_tonight(self, limit=10):
        data = self.call_tool("recommend_tonight", {"limit": limit}, timeout=25)
        out = []
        for entry in data.get("items") or []:
            if not isinstance(entry, dict):
                continue
            title = str(entry.get("title") or "").strip()
            if not title:
                continue
            out.append(
                {
                    "title": title,
                    "kind": str(entry.get("kind") or "Movie").strip(),
                    "year": entry.get("year"),
                    "minutes": int(entry.get("minutes") or 0),
                    "reasons": [str(r).strip() for r in (entry.get("reasons") or []) if str(r or "").strip()],
                }
            )
        return out

    def list_subscriptions(self, keyword=None, limit=30):
        args = {"limit": limit}
        if keyword:
            args["keyword"] = str(keyword).strip()
        data = self.call_tool("list_subscriptions", args, timeout=20)
        out = []
        for entry in data.get("items") or []:
            if not isinstance(entry, dict) or entry.get("id") is None:
                continue
            out.append(
                {
                    "id": int(entry["id"]),
                    "tmdb_id": entry.get("tmdb_id"),
                    "title": str(entry.get("title") or "").strip(),
                    "media_type": str(entry.get("media_type") or "tv").strip(),
                    "year": entry.get("year"),
                    "season": int(entry.get("season") or 0),
                    "status": str(entry.get("status") or "").strip(),
                    "existing_episodes": int(entry.get("existing_episodes") or 0),
                    "total_episodes": int(entry.get("total_episodes") or 0),
                }
            )
        return out

    def propose_search_subscription(self, subscription_id=None, reason="Vyo Kodi 触发立即搜索补齐"):
        args = {"reason": reason}
        if subscription_id and int(subscription_id) > 0:
            args["subscription_id"] = int(subscription_id)
        res = self._parse_action(self.call_tool("propose_search_subscription", args, timeout=25), "已触发 Muvyo 立即搜索")
        if not res["executed"] and res["proposal_id"]:
            res = self.confirm_proposal(res["proposal_id"])
        return res

    def propose_subscription(self, title, media_type="tv", tmdb_id=None, year=None, season=1, reason="Vyo Kodi 添加订阅"):
        args = {"title": (title or "").strip(), "media_type": media_type or "tv", "reason": reason}
        if tmdb_id and int(tmdb_id) > 0:
            args["tmdb_id"] = int(tmdb_id)
        if year and str(year).isdigit():
            args["year"] = int(year)
        if (media_type or "tv") == "tv" and season and str(season).isdigit():
            args["season"] = int(season)
        res = self._parse_action(self.call_tool("propose_subscription", args, timeout=30), "已创建追更订阅")
        if not res["executed"] and res["proposal_id"]:
            res = self.confirm_proposal(res["proposal_id"])
        return res
