"""Small Shopify Admin API client for the GitHub jobs.

It gets an access token with the client credentials grant (the store's own
Dev Dashboard app; a token lasts about 24 hours and is renewed when needed)
and runs GraphQL calls, waiting whenever Shopify's rate limit runs low.

Settings come from the environment (GitHub secrets):
  SHOPIFY_SHOP           the myshopify name, e.g. iuxbz9-w5
  SHOPIFY_CLIENT_ID      from the app's Settings in the Dev Dashboard
  SHOPIFY_CLIENT_SECRET  from the app's Settings in the Dev Dashboard
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

API_VERSION = "2026-10"
RETRY_CODES = (429, 500, 502, 503, 504)


class Shopify:
    def __init__(self, shop=None, client_id=None, client_secret=None):
        self.shop = (shop or os.environ["SHOPIFY_SHOP"]).replace(".myshopify.com", "").strip()
        self.client_id = client_id or os.environ["SHOPIFY_CLIENT_ID"]
        self.client_secret = client_secret or os.environ["SHOPIFY_CLIENT_SECRET"]
        self.token = None
        self.token_until = 0
        self.scopes = ""

    def _get_token(self):
        body = urllib.parse.urlencode({
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
        }).encode()
        req = urllib.request.Request(
            f"https://{self.shop}.myshopify.com/admin/oauth/access_token", data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "replace")
            raise SystemExit(f"Shopify refused the app's client ID / secret (HTTP {e.code}): {detail}")
        self.token = data["access_token"]
        self.token_until = time.time() + int(data.get("expires_in", 86399)) - 600
        self.scopes = data.get("scope", "")

    def graphql(self, query, variables=None, tries=6):
        payload = json.dumps({"query": query, "variables": variables or {}}).encode()
        for attempt in range(tries):
            if not self.token or time.time() > self.token_until:
                self._get_token()
            req = urllib.request.Request(
                f"https://{self.shop}.myshopify.com/admin/api/{API_VERSION}/graphql.json", data=payload,
                headers={"Content-Type": "application/json", "X-Shopify-Access-Token": self.token})
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    data = json.load(r)
            except urllib.error.HTTPError as e:
                if e.code == 401:
                    self.token = None
                if (e.code in RETRY_CODES or e.code == 401) and attempt < tries - 1:
                    time.sleep(2 * 2 ** attempt)
                    continue
                raise
            except (urllib.error.URLError, TimeoutError):
                if attempt < tries - 1:
                    time.sleep(2 * 2 ** attempt)
                    continue
                raise
            errors = data.get("errors")
            if errors and any((e.get("extensions") or {}).get("code") == "THROTTLED" for e in errors):
                if attempt < tries - 1:
                    time.sleep(5 * (attempt + 1))
                    continue
            if errors:
                raise RuntimeError("GraphQL errors: " + json.dumps(errors)[:500])
            self._pace(data)
            return data["data"]
        raise RuntimeError("Shopify kept refusing the request")

    @staticmethod
    def _pace(data):
        """Sleep if the rate-limit bucket is nearly empty."""
        cost = (data.get("extensions") or {}).get("cost") or {}
        status = cost.get("throttleStatus") or {}
        available, rate = status.get("currentlyAvailable"), status.get("restoreRate")
        need = max(cost.get("requestedQueryCost") or 0, 200)
        if available is not None and rate and available < need:
            time.sleep(min(30, (need - available) / rate + 1))
