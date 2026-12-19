from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import deploy_github  # noqa: E402


def _fake_token(suffix: str = "AbCdEf1234567890") -> str:
    # Build dynamically so this test file never triggers secret-scanning regexes.
    return "gh" + "p_" + suffix


class TestDeployToken(unittest.TestCase):
    def test_default_token_file_is_outside_repo(self) -> None:
        token_path = deploy_github.DEFAULT_TOKEN_FILE.resolve()
        self.assertEqual(token_path.name, ".market-takip-github.dpapi")
        self.assertNotIn(REPO_ROOT.resolve(), token_path.parents)

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI required")
    def test_dpapi_roundtrip_and_no_plaintext_on_disk(self) -> None:
        secret = _fake_token("RoundTripSecret987654")
        with tempfile.TemporaryDirectory() as tmp:
            token_file = Path(tmp) / "nested" / "tok.dpapi"
            saved = deploy_github.save_dpapi_token(secret, token_file)
            self.assertEqual(saved, token_file)
            self.assertTrue(token_file.is_file())

            raw_bytes = token_file.read_bytes()
            self.assertGreater(len(raw_bytes), 0)
            self.assertNotIn(secret.encode("utf-8"), raw_bytes)
            self.assertNotIn(b"RoundTripSecret987654", raw_bytes)

            loaded = deploy_github.load_dpapi_token(token_file)
            self.assertEqual(loaded, secret)

    def test_load_dpapi_missing_or_corrupt_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does-not-exist.dpapi"
            self.assertEqual(deploy_github.load_dpapi_token(missing), "")

            empty = Path(tmp) / "empty.dpapi"
            empty.write_bytes(b"")
            self.assertEqual(deploy_github.load_dpapi_token(empty), "")

            if os.name == "nt":
                corrupt = Path(tmp) / "corrupt.dpapi"
                corrupt.write_bytes(b"not-a-valid-dpapi-blob")
                stderr_buf = io.StringIO()
                with redirect_stderr(stderr_buf):
                    self.assertEqual(deploy_github.load_dpapi_token(corrupt), "")
                self.assertIn("DPAPI", stderr_buf.getvalue())

    def test_non_windows_graceful_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            token_file = Path(tmp) / "tok.dpapi"
            with mock.patch.object(deploy_github.os, "name", "posix"):
                self.assertEqual(deploy_github.load_dpapi_token(token_file), "")
                with self.assertRaises(RuntimeError):
                    deploy_github.save_dpapi_token(_fake_token("PosixTest"), token_file)

    def test_load_dotenv_token_variants(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(deploy_github.load_dotenv_token(root), "")

            t1 = _fake_token("DoubleQuoted111")
            (root / ".env").write_text(f'# comment\nOTHER=1\nGITHUB_TOKEN="{t1}"\n', encoding="utf-8")
            self.assertEqual(deploy_github.load_dotenv_token(root), t1)

            t2 = _fake_token("SingleQuoted222")
            (root / ".env").write_text(f"export GITHUB_TOKEN = '{t2}'\n", encoding="utf-8-sig")
            self.assertEqual(deploy_github.load_dotenv_token(root), t2)

            t3 = _fake_token("InlineComment333")
            (root / ".env").write_text(f"GITHUB_TOKEN={t3} # trailing comment\n", encoding="utf-8")
            self.assertEqual(deploy_github.load_dotenv_token(root), t3)

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI required")
    def test_resolve_precedence_env_dotenv_dpapi(self) -> None:
        tok_env = _fake_token("FromEnv111")
        tok_dotenv = _fake_token("FromDotenv222")
        tok_dpapi = _fake_token("FromDpapi333")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            token_file = root / "external.dpapi"
            deploy_github.save_dpapi_token(tok_dpapi, token_file)
            (root / ".env").write_text(f'GITHUB_TOKEN="{tok_dotenv}"\n', encoding="utf-8")

            with mock.patch.dict(os.environ, {"GITHUB_TOKEN": tok_env}, clear=False):
                self.assertEqual(
                    deploy_github.resolve_github_token(root, token_file),
                    (tok_env, "env"),
                )

            with mock.patch.dict(os.environ, {"GITHUB_TOKEN": ""}, clear=False):
                self.assertEqual(
                    deploy_github.resolve_github_token(root, token_file),
                    (tok_dotenv, ".env"),
                )

            (root / ".env").unlink()
            with mock.patch.dict(os.environ, {"GITHUB_TOKEN": ""}, clear=False):
                self.assertEqual(
                    deploy_github.resolve_github_token(root, token_file),
                    (tok_dpapi, "dpapi"),
                )

            token_file.unlink()
            with mock.patch.dict(os.environ, {"GITHUB_TOKEN": ""}, clear=False):
                self.assertEqual(deploy_github.resolve_github_token(root, token_file), ("", ""))

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI required")
    def test_cli_save_clear_and_deploy_source_never_leak_token(self) -> None:
        secret = _fake_token("CliNeverLeak999")
        with tempfile.TemporaryDirectory() as tmp:
            token_file = Path(tmp) / "cli.dpapi"
            with mock.patch.object(deploy_github, "DEFAULT_TOKEN_FILE", token_file):
                # Save from getpass (no env)
                out = io.StringIO()
                with (
                    mock.patch.dict(os.environ, {"GITHUB_TOKEN": ""}, clear=False),
                    mock.patch.object(deploy_github.getpass, "getpass", return_value=secret),
                    redirect_stdout(out),
                ):
                    rc = deploy_github.main(["--save-token"])
                self.assertEqual(rc, 0)
                self.assertTrue(token_file.is_file())
                self.assertNotIn(secret, out.getvalue())
                self.assertNotIn(secret.encode("utf-8"), token_file.read_bytes())

                # Normal deploy uses dpapi and never prints token
                out = io.StringIO()
                with (
                    mock.patch.dict(os.environ, {"GITHUB_TOKEN": ""}, clear=False),
                    mock.patch.object(deploy_github, "deploy", return_value=0) as mock_deploy,
                    redirect_stdout(out),
                ):
                    rc = deploy_github.main([])
                self.assertEqual(rc, 0)
                mock_deploy.assert_called_once()
                self.assertEqual(mock_deploy.call_args.args[1], secret)
                self.assertIn("DPAPI", out.getvalue())
                self.assertNotIn(secret, out.getvalue())

                # Clear removes file
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = deploy_github.main(["--clear-token"])
                self.assertEqual(rc, 0)
                self.assertFalse(token_file.exists())

                # Clear again is idempotent exit 0
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = deploy_github.main(["--clear-token"])
                self.assertEqual(rc, 0)

    def test_collect_and_privacy_check_ignore_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(f"GITHUB_TOKEN={_fake_token('ShouldBeIgnored')}\n", encoding="utf-8")
            (root / "app.py").write_text("print('clean')\n", encoding="utf-8")

            files = deploy_github.collect_project_files(root)
            rel_paths = [p for p, _ in files]
            self.assertNotIn(".env", rel_paths)
            self.assertIn("app.py", rel_paths)
            self.assertEqual(deploy_github.check_privacy_and_secrets(files), [])

            # Sanity-check the real privacy scanner still flags a leaked token in tracked code.
            dirty_files = [("leak.py", f"TOKEN = '{_fake_token('ShouldBeFlagged')}'\n".encode("utf-8"))]
            violations = deploy_github.check_privacy_and_secrets(dirty_files)
            self.assertTrue(any("GitHub classic token" in v for v in violations))


if __name__ == "__main__":
    unittest.main()
