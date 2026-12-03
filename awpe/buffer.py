"""Buffer GraphQL client. Provider response bodies never enter logs or Git."""
from datetime import datetime, timezone
from http.client import HTTPException
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


ENDPOINT = "https://api.buffer.com"
POLICY = re.compile(r'"([^"]+)"\s*;\s*r=(\d+)\s*;\s*t=(\d+)')
POLICY_WINDOW = re.compile(r'"([^"]+)"[^,]*?;\s*w=(\d+)')
LONG_WINDOW = re.compile(r"(?:^|[^\d])30[\s_-]*(?:d|day|days)(?:$|[^a-z])", re.IGNORECASE)
THIRTY_DAYS = 30 * 86400

CHANNEL = """
query Channel($org: OrganizationId!) {
  account { organizations { id } }
  channels(input: {organizationId: $org}) { id name service }
}
"""
CREATE = """
mutation Create($input: CreatePostInput!) {
  createPost(input: $input) {
    __typename
    ... on PostActionSuccess { post { id status } }
    ... on MutationError { message }
  }
}
"""
HISTORY = """
query History($input: PostsInput!, $after: String) {
  posts(first: 50, input: $input, after: $after) {
    edges { node { id channelId text status } }
    pageInfo { hasNextPage endCursor }
  }
}
"""


class BufferError(Exception):
    def __init__(self, code, *, retry=0, rejected=False):
        super().__init__(code)
        self.retry = retry
        self.rejected = rejected


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def retry_after(headers):
    raw = headers.get("Retry-After", "")
    return max(60, int(raw)) if raw.isascii() and raw.isdecimal() else 3600


def read_policies(headers):
    durations = {
        name: int(seconds)
        for name, seconds in POLICY_WINDOW.findall(",".join(headers.get_all("RateLimit-Policy", [])))
    }
    return {
        name: {
            "remaining": int(remaining),
            "reset": int(reset),
            "30_day": durations.get(name) == THIRTY_DAYS or bool(LONG_WINDOW.search(name)),
        }
        for name, remaining, reset in POLICY.findall(",".join(headers.get_all("RateLimit", [])))
    }


class Buffer:
    def __init__(self, config, key, reserve, observe):
        self.config = config
        self.key = key
        self.reserve = reserve
        self.observe = observe
        self.quota_diagnostics = False

    def call(self, query, variables):
        if not self.key:
            raise BufferError("buffer_key_missing", retry=21600, rejected=True)
        self.reserve()
        request = Request(ENDPOINT, json.dumps({"query": query, "variables": variables}).encode(), {
            "Authorization": "Bearer " + self.key, "Content-Type": "application/json"
        })
        try:
            with build_opener(NoRedirect()).open(request, timeout=25) as response:
                policies = read_policies(response.headers)
                if self.quota_diagnostics:
                    names = sorted({name.lower() for name in response.headers.keys()
                                    if re.fullmatch(r"(?:x-)?rate-?limit(?:-[a-z-]+)?", name.lower())})
                    print("Quota header names:", ", ".join(names) or "(none)")
                    print("Parsed quota policies:", len(policies))
                    print("Policy window seconds:", ", ".join(
                        seconds for _, seconds in POLICY_WINDOW.findall(
                            ",".join(response.headers.get_all("RateLimit-Policy", []))
                        )
                    ) or "(none)")
                self.observe(policies)
                result = json.load(response)
        except HTTPError as error:
            self.observe(read_policies(error.headers))
            if error.code == 429:
                raise BufferError("buffer_http_429", retry=retry_after(error.headers), rejected=True) from None
            if error.code in (401, 403):
                raise BufferError(f"buffer_http_{error.code}", retry=21600, rejected=True) from None
            raise BufferError(f"buffer_http_{error.code}") from None
        except (URLError, OSError, ValueError, HTTPException):
            raise BufferError("buffer_transport_or_json") from None
        if not isinstance(result, dict) or result.get("errors") or not isinstance(result.get("data"), dict):
            raise BufferError("buffer_graphql_error")
        return result["data"]

    def check_channel(self):
        data = self.call(CHANNEL, {"org": self.config["organization"]})
        orgs = (data.get("account") or {}).get("organizations") or []
        channels = data.get("channels") or []
        if not any(org["id"] == self.config["organization"] for org in orgs) or not any(
            channel["id"] == self.config["channel"]
            and channel["service"] == "twitter"
            and channel["name"].lstrip("@").casefold() == self.config["twitter_site"].lstrip("@").casefold()
            for channel in channels
        ):
            raise BufferError("buffer_target_mismatch", retry=21600, rejected=True)

    def send(self, text):
        data = self.call(CREATE, {"input": {
            "text": text, "channelId": self.config["channel"], "schedulingType": "automatic", "mode": "shareNow"
        }})
        result = data.get("createPost") or {}
        if result.get("__typename") == "PostActionSuccess":
            post = result.get("post") or {}
            if post.get("id") and post.get("status"):
                return post
        if "message" in result:
            kind = result.get("__typename", "")
            safe_kind = kind if re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,70}", kind) else "MutationError"
            raise BufferError("buffer_mutation_" + safe_kind, rejected=True)
        raise BufferError("buffer_create_response_unknown")

    def history(self, since, after=None):
        data = self.call(HISTORY, {"input": {
            "organizationId": self.config["organization"],
            "filter": {
                "channelIds": [self.config["channel"]],
                "startDate": datetime.fromtimestamp(since, timezone.utc).isoformat().replace("+00:00", "Z"),
                "status": ["draft", "error", "needs_approval", "scheduled", "sending", "sent"],
            },
            "sort": [{"field": "createdAt", "direction": "desc"}],
        }, "after": after})
        return data["posts"]
