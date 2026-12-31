"""Direct calls to two operator-selected apps. No model turn or tool discovery."""
import json
import os
import re
import signal
import subprocess
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from threading import Timer

TOOLS = {
    "gmail": {"gmail.get_profile", "gmail.read_email", "gmail.create_draft", "gmail.send_email"},
    "slack": {"slack.slack_read_user_profile", "slack.slack_list_workspaces",
              "slack.slack_read_thread", "slack.slack_send_message"},
}


class Apps:
    def __init__(self, service, process):
        self.service = service
        self.process = process
        self.serial = 0

    def _rpc(self, method, params, notify=False):
        self.serial += 1
        data = {"method": method, "params": params}
        if not notify:
            data["id"] = self.serial
        print(json.dumps(data), file=self.process.stdin, flush=True)
        if notify:
            return
        while True:
            line = self.process.stdout.readline(6 * 1024 * 1024)
            if not line.endswith("\n"):
                raise ValueError("Missing or oversized reply")
            message = json.loads(line)
            if "method" in message and "id" in message:
                raise PermissionError("Interactive authorization required")
            if message.get("id") == self.serial:
                if "error" in message:
                    raise ValueError("App unavailable")
                return message["result"]

    def start(self, cwd):
        self._rpc("initialize", {"clientInfo": {"name": "knotshift", "version": "1.0.0"},
                                 "capabilities": {"experimentalApi": True}})
        self._rpc("initialized", {}, notify=True)
        thread = self._rpc("thread/start", {"cwd": cwd, "sandbox": "read-only",
                                             "ephemeral": True, "environments": []})
        self.thread = thread["thread"]["id"]

    def call(self, tool, **kwargs):
        if tool not in TOOLS[self.service]:
            raise PermissionError("Unsupported operation")
        result = self._rpc("mcpServer/tool/call", {"threadId": self.thread, "server": "codex_apps",
                                                   "tool": tool, "arguments": kwargs})
        if result.get("isError"):
            raise ValueError("App request failed")
        fields = result.get("structuredContent")
        if isinstance(fields, dict):
            return fields
        text = result["content"][0]["text"]
        try:
            fields = json.loads(text)
        except ValueError:
            fields = {"result": text}
        if not isinstance(fields, dict):
            raise ValueError("Invalid app response")
        return fields

    def identity(self):
        if self.service == "gmail":
            email = self.call("gmail.get_profile")["email"]
            if not re.fullmatch(r"[^@\s]+@[^@\s]+", email) or not email.isprintable():
                raise ValueError("Invalid mailbox")
            return email
        workspaces = self.call("slack.slack_list_workspaces")
        team, = workspaces["teams"]
        profile = self.call("slack.slack_read_user_profile")["result"]
        user = re.match(r"User ID: (U[A-Z0-9]+)\n", profile)
        if (not user or not re.fullmatch(r"T[A-Z0-9]+", team["id"]) or workspaces["ok"] is not True
                or (workspaces.get("response_metadata") or {}).get("next_cursor")):
            raise ValueError("Ambiguous Slack account")
        return f'{team["id"]} · {user[1]}'


@contextmanager
def session(service):
    command = ["codex", "app-server", "--stdio", "--disable", "hooks", "--disable", "shell_tool",
               "--disable", "plugins", "--disable", "remote_plugin", "-c", "mcp_servers={}"]
    env = {k: os.environ[k] for k in ("HOME", "USER", "PATH", "LANG") if k in os.environ}
    with TemporaryDirectory() as cwd, subprocess.Popen(
        command, cwd=cwd, env=env, encoding="utf-8", start_new_session=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as process:
        def stop():
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    process.kill()

        timeout = Timer(45, stop)
        timeout.start()
        try:
            client = Apps(service, process)
            client.start(cwd)
            yield client
        finally:
            timeout.cancel()
            timeout.join()
            stop()
