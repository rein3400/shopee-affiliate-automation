from __future__ import annotations

import hashlib
import json
import random
import time
from typing import Any, Callable

import requests

PRODUCT_OFFER_QUERY = """
query($keyword: String!, $listType: Int, $sortType: Int, $page: Int, $limit: Int) {
  productOfferV2(
    keyword: $keyword,
    listType: $listType,
    sortType: $sortType,
    page: $page,
    limit: $limit
  ) {
    nodes {
      itemId
      productName
      priceMin
      priceMax
      commissionRate
      sales
      ratingStar
      imageUrl
      offerLink
      productLink
      shopName
    }
    pageInfo {
      page
      limit
      hasNextPage
    }
  }
}
"""

GENERATE_SHORT_LINK_MUTATION = """
mutation($originUrl: String!, $subIds: [String!]) {
  generateShortLink(input: { originUrl: $originUrl, subIds: $subIds }) {
    shortLink
  }
}
"""


class ShopeeAPIError(RuntimeError):
    """Raised when Shopee Affiliate Open API returns an HTTP or GraphQL error."""


def build_shopee_signature(app_id: str, timestamp: str, payload: str, secret: str) -> str:
    """Compute Shopee Affiliate Open API SHA256 hex digest: AppId + Timestamp + Payload + Secret."""
    raw = f"{app_id}{timestamp}{payload}{secret}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ShopeeAffiliateClient:
    def __init__(
        self,
        app_id: str,
        secret: str,
        endpoint: str = "https://open-api.affiliate.shopee.co.id/graphql",
        timeout: int = 20,
        session: requests.Session | None = None,
    ):
        if not app_id or not secret:
            raise ValueError("SHOPEE_APP_ID and SHOPEE_SECRET are required for Shopee Affiliate API.")
        self.app_id = app_id
        self.secret = secret
        self.endpoint = endpoint
        self.timeout = timeout
        self.session = session or requests.Session()

    def graphql(
        self,
        query: str,
        variables: dict[str, Any] | None = None,
        *,
        timestamp: int | None = None,
    ) -> dict[str, Any]:
        payload = json.dumps(
            {"query": query.strip(), "variables": variables or {}},
            separators=(",", ":"),
            ensure_ascii=False,
        )
        ts = str(int(time.time()) if timestamp is None else int(timestamp))
        sig = build_shopee_signature(self.app_id, ts, payload, self.secret)

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"SHA256 Credential={self.app_id},Timestamp={ts},Signature={sig}",
        }
        resp = self.session.post(
            self.endpoint,
            headers=headers,
            data=payload.encode("utf-8"),
            timeout=self.timeout,
        )
        try:
            resp.raise_for_status()
        except requests.HTTPError as exc:
            raise ShopeeAPIError(
                f"Shopee HTTP error {resp.status_code}: {resp.text[:300]}"
            ) from exc

        body = resp.json()
        if body.get("errors"):
            err_msg = "; ".join(str(e.get("message", e)) for e in body["errors"])
            raise ShopeeAPIError(f"Shopee GraphQL error: {err_msg}")
        if "data" not in body or body["data"] is None:
            raise ShopeeAPIError(f"Shopee GraphQL returned empty data: {body}")
        return body

    def search_products(
        self,
        keyword: str,
        *,
        page: int = 1,
        limit: int = 20,
        list_type: int = 0,
        sort_type: int = 5,
    ) -> tuple[list[dict[str, Any]], bool]:
        data = self.graphql(
            PRODUCT_OFFER_QUERY,
            {
                "keyword": keyword,
                "listType": list_type,
                "sortType": sort_type,
                "page": page,
                "limit": limit,
            },
        )
        offer = data["data"].get("productOfferV2") or {}
        nodes = offer.get("nodes") or []
        has_next = bool((offer.get("pageInfo") or {}).get("hasNextPage", False))
        return nodes, has_next

    def fetch_fresh_product(
        self,
        account_id: str,
        keywords: str | list[str],
        is_posted_fn: Callable[[str, str | int], bool],
        *,
        max_pages: int = 3,
        limit: int = 20,
    ) -> dict[str, Any] | None:
        """Return the first unposted product with valid image & link across keywords and pages."""
        kw_list = [keywords] if isinstance(keywords, str) else list(keywords)
        for keyword in kw_list:
            for page in range(1, max_pages + 1):
                nodes, has_next = self.search_products(keyword, page=page, limit=limit)
                if not nodes:
                    break
                candidates = list(nodes)
                random.shuffle(candidates)
                for product in candidates:
                    item_id = product.get("itemId")
                    if not item_id:
                        continue
                    if not product.get("imageUrl") or not (
                        product.get("productLink") or product.get("offerLink")
                    ):
                        continue
                    if not is_posted_fn(account_id, item_id):
                        return product
                if not has_next:
                    break
        return None

    def generate_short_link(self, origin_url: str, sub_ids: list[str] | None = None) -> str:
        clean_sub_ids = [s.strip() for s in (sub_ids or []) if s and s.strip()][:5]
        data = self.graphql(
            GENERATE_SHORT_LINK_MUTATION,
            {"originUrl": origin_url, "subIds": clean_sub_ids},
        )
        short_link = (data["data"].get("generateShortLink") or {}).get("shortLink")
        if not short_link:
            raise ShopeeAPIError(f"generateShortLink returned empty shortLink: {data}")
        return str(short_link)
