"""Minimal GitHub REST client (stdlib only) for opening arena PRs."""

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"


class GitHubError(RuntimeError):
    pass


class GitHub:
    def __init__(self, repo, token=None):
        self.repo = repo
        self.token = token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if not self.token:
            raise GitHubError("set GITHUB_TOKEN or GH_TOKEN")
        if "/" not in repo or repo.count("/") != 1:
            raise GitHubError(f"repo must be owner/name, got {repo!r}")

    def _request(self, method, path, data=None):
        url = path if path.startswith("http") else API + path
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "llm-review-playground",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": f"Bearer {self.token}",
        }
        raw = None
        if data is not None:
            raw = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=raw, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read()
                return json.loads(body) if body else None
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:500]
            raise GitHubError(f"{method} {path}: HTTP {exc.code}: {detail}") from None
        except urllib.error.URLError as exc:
            raise GitHubError(f"{method} {path}: {exc.reason}") from None

    def _get_all(self, path):
        items = []
        sep = "&" if "?" in path else "?"
        page = 1
        while True:
            batch = self._request("GET", f"{path}{sep}per_page=100&page={page}") or []
            items.extend(batch)
            if len(batch) < 100:
                return items
            page += 1

    # --- repo / refs ---------------------------------------------------
    def whoami(self):
        return self._request("GET", "/user")["login"]

    def default_branch(self):
        return self._request("GET", f"/repos/{self.repo}")["default_branch"]

    def branch_sha(self, branch):
        ref = self._request("GET", f"/repos/{self.repo}/git/ref/heads/{branch}")
        return ref["object"]["sha"]

    def create_branch(self, branch, from_branch):
        sha = self.branch_sha(from_branch)
        self._request(
            "POST",
            f"/repos/{self.repo}/git/refs",
            {"ref": f"refs/heads/{branch}", "sha": sha},
        )

    def delete_branch(self, branch):
        try:
            self._request("DELETE", f"/repos/{self.repo}/git/refs/heads/{branch}")
        except GitHubError as exc:
            if "HTTP 422" in str(exc) or "HTTP 404" in str(exc):
                return
            raise

    def put_file(self, path, content, message, branch):
        if isinstance(content, str):
            content = content.encode()
        payload = {
            "message": message,
            "content": base64.b64encode(content).decode(),
            "branch": branch,
        }
        quoted = urllib.parse.quote(path, safe="/")
        return self._request("PUT", f"/repos/{self.repo}/contents/{quoted}", payload)

    # --- pull requests -------------------------------------------------
    def open_pr(self, title, body, head, base):
        return self._request(
            "POST",
            f"/repos/{self.repo}/pulls",
            {"title": title, "body": body, "head": head, "base": base},
        )

    def get_pull(self, number):
        return self._request("GET", f"/repos/{self.repo}/pulls/{number}")

    def list_reviews(self, number):
        return self._get_all(f"/repos/{self.repo}/pulls/{number}/reviews")

    def list_review_comments(self, number):
        return self._get_all(f"/repos/{self.repo}/pulls/{number}/comments")

    def list_issue_comments(self, number):
        return self._get_all(f"/repos/{self.repo}/issues/{number}/comments")

    def list_pull_files(self, number):
        return [
            f["filename"] for f in self._get_all(f"/repos/{self.repo}/pulls/{number}/files")
        ]

    def get_file(self, path, ref=None):
        quoted = urllib.parse.quote(path, safe="/")
        suffix = f"?ref={urllib.parse.quote(ref)}" if ref else ""
        data = self._request("GET", f"/repos/{self.repo}/contents/{quoted}{suffix}")
        if isinstance(data, dict) and data.get("content"):
            return base64.b64decode(data["content"]).decode(errors="replace")
        return None

    def create_issue(self, title, body):
        return self._request(
            "POST",
            f"/repos/{self.repo}/issues",
            {"title": title, "body": body},
        )

    def add_issue_comment(self, number, body):
        return self._request(
            "POST",
            f"/repos/{self.repo}/issues/{number}/comments",
            {"body": body},
        )

    def reply_to_review_comment(self, number, comment_id, body):
        return self._request(
            "POST",
            f"/repos/{self.repo}/pulls/{number}/comments/{comment_id}/replies",
            {"body": body},
        )

    def close_pull(self, number):
        return self._request(
            "PATCH", f"/repos/{self.repo}/pulls/{number}", {"state": "closed"}
        )
