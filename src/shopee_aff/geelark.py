from __future__ import annotations

import hashlib
import time
import uuid
from pathlib import Path
from typing import Any

import requests


class GeeLarkAPIError(RuntimeError):
    """Raised when GeeLark OpenAPI returns an HTTP error or non-zero business code."""

    def __init__(self, message: str, *, code: int | None = None, trace_id: str | None = None):
        super().__init__(message)
        self.code = code
        self.trace_id = trace_id


def build_geelark_key_signature(
    app_id: str,
    trace_id: str,
    ts_ms: str,
    nonce: str,
    api_key: str,
) -> str:
    """
    Official GeeLark Key verification formula (docs/en/User Guide/Cloud Phone/Request_Instructions.md):
    SHA256(appId + traceId + ts + nonce + apiKey) uppercase hex digest.
    """
    raw = f"{app_id}{trace_id}{ts_ms}{nonce}{api_key}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest().upper()


class GeeLarkClient:
    """
    Official GeeLark OpenAPI client supporting both Token Mode and Key Mode.

    Verified endpoints from GeeLark/geelark-openapi:
    - POST /open/v1/upload/getUrl
    - POST /open/v1/rpa/task/threadsImage
    - POST /open/v1/task/add (taskType=1 TikTok video, taskType=2 TikTok warmup, taskType=3 image set)
    - POST /open/v1/phone/list
    - POST /open/v1/task/query
    """

    def __init__(
        self,
        *,
        base_url: str = "https://openapi.geelark.com",
        api_token: str = "",
        app_id: str = "",
        api_key: str = "",
        timeout: int = 30,
        session: requests.Session | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_token = api_token.strip()
        self.app_id = app_id.strip()
        self.api_key = api_key.strip()
        self.timeout = timeout
        self.session = session or requests.Session()

        # Backward compatibility: if only GEELARK_API_KEY is set without APP_ID, treat it as Bearer token
        if not self.api_token and self.api_key and not self.app_id:
            self.api_token = self.api_key

        if not self.api_token and not (self.app_id and self.api_key):
            raise ValueError(
                "GeeLark credentials missing. Set GEELARK_API_TOKEN (Token mode) "
                "or both GEELARK_APP_ID and GEELARK_API_KEY (Key mode)."
            )

    @property
    def auth_mode(self) -> str:
        return "key" if (self.app_id and self.api_key) else "token"

    def build_headers(
        self,
        *,
        trace_id: str | None = None,
        ts_ms: int | None = None,
    ) -> dict[str, str]:
        tid = trace_id or str(uuid.uuid4())
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "traceId": tid,
        }
        if self.auth_mode == "key":
            ts = str(int(time.time() * 1000) if ts_ms is None else int(ts_ms))
            nonce = tid[:6]
            sign = build_geelark_key_signature(self.app_id, tid, ts, nonce, self.api_key)
            headers.update(
                {
                    "appId": self.app_id,
                    "ts": ts,
                    "nonce": nonce,
                    "sign": sign,
                }
            )
        else:
            headers["traceId"] = tid.upper()
            headers["Authorization"] = f"Bearer {self.api_token}"
        return headers

    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        headers = self.build_headers()
        resp = self.session.post(url, headers=headers, json=body, timeout=self.timeout)
        try:
            resp.raise_for_status()
        except requests.HTTPError as exc:
            raise GeeLarkAPIError(
                f"GeeLark HTTP error {resp.status_code} on {path}: {resp.text[:300]}",
                trace_id=headers.get("traceId"),
            ) from exc

        payload = resp.json()
        code = payload.get("code")
        if code != 0:
            raise GeeLarkAPIError(
                f"GeeLark API error on {path}: code={code}, msg={payload.get('msg')}, data={payload.get('data')}",
                code=code,
                trace_id=payload.get("traceId") or headers.get("traceId"),
            )
        return payload

    def upload_temp_file(self, local_file_path: str | Path) -> str:
        """
        2-step GeeLark temporary file upload (POST /open/v1/upload/getUrl + PUT uploadUrl).
        Returns the resourceUrl usable in Threads and TikTok tasks.
        """
        file_path = Path(local_file_path)
        if not file_path.exists():
            raise FileNotFoundError(f"File to upload does not exist: {file_path}")

        ext = file_path.suffix.lstrip(".").lower()
        if ext == "jpeg":
            ext = "jpg"
        if not ext:
            raise ValueError(f"Cannot infer fileType from filename: {file_path.name}")

        res = self.post("/open/v1/upload/getUrl", {"fileType": ext})
        data = res.get("data") or {}
        upload_url = data.get("uploadUrl")
        resource_url = data.get("resourceUrl")
        if not upload_url or not resource_url:
            raise GeeLarkAPIError(f"Missing uploadUrl/resourceUrl in GeeLark response: {res}")

        with file_path.open("rb") as fh:
            put_resp = self.session.put(upload_url, data=fh, timeout=max(60, self.timeout))
        try:
            put_resp.raise_for_status()
        except requests.HTTPError as exc:
            raise GeeLarkAPIError(
                f"GeeLark temp PUT upload failed ({put_resp.status_code}): {put_resp.text[:300]}"
            ) from exc

        return str(resource_url)

    def publish_threads_image(
        self,
        *,
        env_id: str,
        title: str,
        images: list[str],
        schedule_at: int,
        name: str = "",
        remark: str = "",
        topic: str | None = None,
    ) -> str:
        """
        Schedule a Threads image+text post via POST /open/v1/rpa/task/threadsImage.
        Docs: title max 500 chars, id is cloud phone ID, images is list of uploaded resource URLs.
        """
        payload: dict[str, Any] = {
            "id": env_id,
            "scheduleAt": int(schedule_at),
            "title": title[:500],
            "images": images,
        }
        if name:
            payload["name"] = name[:128]
        if remark:
            payload["remark"] = remark[:200]
        if topic:
            payload["topic"] = topic

        res = self.post("/open/v1/rpa/task/threadsImage", payload)
        return str((res.get("data") or {}).get("taskId", ""))

    def publish_tiktok_video(
        self,
        *,
        env_id: str,
        video_url: str,
        video_desc: str,
        schedule_at: int,
        cover_url: str | None = None,
        plan_name: str = "",
        remark: str = "",
        max_try_times: int = 2,
    ) -> list[str]:
        """
        Schedule a TikTok video post via POST /open/v1/task/add (taskType=1).
        Docs: videoDesc max 4000 chars, envId is cloud phone ID, video is uploaded mp4 URL.
        """
        task_item: dict[str, Any] = {
            "scheduleAt": int(schedule_at),
            "envId": env_id,
            "video": video_url,
            "videoDesc": video_desc[:4000],
            "maxTryTimes": max(0, min(3, int(max_try_times))),
        }
        if cover_url:
            task_item["cover"] = cover_url

        payload: dict[str, Any] = {
            "taskType": 1,
            "list": [task_item],
        }
        if plan_name:
            payload["planName"] = plan_name[:128]
        if remark:
            payload["remark"] = remark[:200]

        res = self.post("/open/v1/task/add", payload)
        return [str(tid) for tid in (res.get("data") or {}).get("taskIds", [])]

    def schedule_tiktok_warmup(
        self,
        *,
        env_id: str,
        schedule_at: int,
        action: str = "browse video",
        duration_minutes: int = 10,
        keywords: list[str] | None = None,
        plan_name: str = "tiktok-warmup",
    ) -> list[str]:
        """Schedule a TikTok account warmup task via POST /open/v1/task/add (taskType=2)."""
        task_item: dict[str, Any] = {
            "scheduleAt": int(schedule_at),
            "envId": env_id,
            "action": action,
            "duration": int(duration_minutes),
        }
        if keywords:
            task_item["keywords"] = keywords

        res = self.post(
            "/open/v1/task/add",
            {
                "planName": plan_name[:128],
                "taskType": 2,
                "list": [task_item],
            },
        )
        return [str(tid) for tid in (res.get("data") or {}).get("taskIds", [])]

    def list_phones(self, *, page: int = 1, page_size: int = 50) -> dict[str, Any]:
        """Fetch cloud phones from POST /open/v1/phone/list to discover geelark_env_id values."""
        res = self.post("/open/v1/phone/list", {"page": page, "pageSize": page_size})
        return res.get("data") or {}
