import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class CompilerCacheTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.source = self.root / "cache"
        self.source.mkdir()
        (self.source / "entry").write_bytes(b"compiler cache test")
        self.sealed = self.root / "encrypted"
        self.output = self.root / "output"
        self.env = dict(os.environ, RUNNER_TEMP=str(self.root), CI_CACHE_KEY="temporary-test-key",
                        TDOT_BAZEL_CACHE_DIR=str(self.source), TDOT_ENCRYPTED_CACHE_DIR=str(self.sealed),
                        GITHUB_OUTPUT=str(self.output))

    def cache(self, action, **env):
        script = Path(__file__).parents[1] / "bazel-cache.sh"
        return subprocess.run(["bash", str(script), action], env={**self.env, **env}, capture_output=True)

    def test_streamed_cache_round_trip_and_tamper_rejection(self):
        self.cache("save").check_returncode()
        self.assertEqual(self.output.read_text(), "ready=true\n")
        restored = self.root / "restored"
        self.cache("restore", TDOT_BAZEL_CACHE_DIR=str(restored)).check_returncode()
        self.assertEqual((restored / "entry").read_bytes(), b"compiler cache test")
        with (self.sealed / "cache.enc").open("ab") as archive:
            archive.write(b"modified")
        self.assertNotEqual(self.cache("restore").returncode, 0)

    def test_partial_archive_never_becomes_uploadable(self):
        tar = self.root / "tar"
        tar.write_text("#!/bin/sh\nprintf partial\nexit 1\n")
        tar.chmod(0o700)
        result = self.cache("save", PATH=str(self.root) + os.pathsep + self.env["PATH"])
        result.check_returncode()
        self.assertIn(b"::warning::", result.stdout)
        self.assertFalse(self.output.exists())
        self.assertFalse((self.sealed / "cache.enc").exists())
        self.assertTrue((self.source / "entry").exists())
