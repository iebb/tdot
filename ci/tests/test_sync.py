import importlib.util
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("sync", Path(__file__).parents[1] / "sync-upstream.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


class SyncTests(unittest.TestCase):
    def test_protected_paths(self):
        for path in (".env", ".github/workflows/build.yml", "ci/build.sh", "Nagram/../../.env", "Telegram/key.p8", "/Nagram/file.swift", "CLAUDE.md", "AGENTS.md", "build-system/appstore-configuration.json", "Nagram/.git/config", "."):
            self.assertFalse(sync.allowed(path))
        self.assertTrue(sync.allowed("submodules/TelegramUI/Chat.swift"))
        for path in ("MODULE.bazel", "MODULE.bazel.lock", ".bazelrc", ".gitmodules", "build-system/Make/Make.py", "NewLibrary/BUILD"):
            self.assertTrue(sync.allowed(path))

    def test_secrets_and_markers_rejected(self):
        for data in (b'APP_ID = 12345678', b'APP_HASH = "' + b'a' * 32 + b'"',
                     b'sk-or-v1-example', b'<<<<<<< ours\nsecret\n', b'-----BEGIN PRIVATE KEY-----'):
            with self.assertRaises(RuntimeError):
                sync.scan(data)

    def test_translation_separators_do_not_look_like_conflicts(self):
        sync.scan(b'"Format" = "Help us\n================================\nDetails";\n')
        with self.assertRaisesRegex(RuntimeError, "Unresolved merge markers"):
            sync.scan(b'<<<<<<< branch\r\nours\r\n=======\r\ntheirs\r\n>>>>>>> upstream\r\n')

    def test_clean_merge_keeps_both_sides_without_model(self):
        base = b"a\nb\nc\nd\ne\n"
        ours = b"A\nb\nc\nd\ne\n"
        theirs = b"a\nb\nc\nd\nE\n"
        reviewer = sync.Reviewer()
        self.assertEqual(sync.merge("Nagram/test.swift", base, ours, theirs, reviewer), b"A\nb\nc\nd\nE\n")
        self.assertEqual(reviewer.calls, 0)

    def test_model_resolves_only_conflict(self):
        reviewer = sync.Reviewer()
        with patch.object(reviewer, "ask", return_value={"decision": "merge", "content": "overlay + upstream\n"}):
            merged = sync.merge("Nagram/test.swift", b"start\na\nend\n", b"start\nb\nend\n", b"start\nc\nend\n", reviewer)
        self.assertEqual(merged, b"start\noverlay + upstream\nend\n")

    def test_model_batches_overlaps_in_the_same_file(self):
        base = b"one\ncontext\ncontext two\ncontext three\ntwo\n"
        ours = base.replace(b"one\n", b"our first\n").replace(b"\ntwo\n", b"\nour second\n")
        theirs = base.replace(b"one\n", b"their first\n").replace(b"\ntwo\n", b"\ntheir second\n")
        reviewer = sync.Reviewer()
        with patch.object(reviewer, "ask", return_value={"decision": "merge", "hunks": ["first", "second"]}) as ask:
            merged = sync.merge("Nagram/Example.swift", base, ours, theirs, reviewer)
        self.assertEqual(merged, b"first\ncontext\ncontext two\ncontext three\nsecond\n")
        self.assertEqual(ask.call_count, 1)

    def test_moved_profile_role_badge_is_removed_without_affecting_telegram_badge(self):
        swift = b"""final class ProfileHeaderView {
    private let badge = ComponentView<Empty>()
    private let nagramBadge = NagramProfileBadgeView()
    var onNagramBadgeTap: ((UIView) -> Void)?
    @objc private func nagramBadgeTapped() {
        self.onNagramBadgeTap?(self.nagramBadge)
    }
    func update(title: String, nagramBadgeTitle: String? = nil) {
        let roleSize = self.nagramBadge.update(title: nagramBadgeTitle)
        if roleSize.width > 0.0 {
            self.nagramBadge.alpha = 1.0
        }
        self.badge.update(title: title)
    }
}
"""
        source = sync.without_profile_badges("submodules/TelegramUI/Components/PeerInfo/ProfileHeaderView.swift", swift)
        self.assertIn(b"self.badge.update(title: title)", source)
        self.assertIsNone(sync.ROLE_BADGE.search(source.decode()))
        self.assertFalse(sync.allowed(sync.PROFILE_BADGE_SOURCE))

    def test_settings_reorganization_gets_complete_file_context(self):
        reviewer = sync.Reviewer()
        with patch.object(reviewer, "ask", return_value={"decision": "merge", "content": "", "edits": [{"startLine": 1, "endLine": 1, "replacement": "resolved\n"}]}) as ask:
            merged = sync.merge("Nagram/SettingsUI/Example.swift", b"base\n", b"ours\n", b"upstream\n", reviewer)
        self.assertEqual(merged, b"resolved\n")
        self.assertTrue(ask.call_args.args[0].startswith("Resolve complete file"))
        self.assertEqual(ask.call_args.args[1]["ours"], "ours\n")
        self.assertIn("categoryHub", ask.call_args.args[1])

    def test_new_changes_merge_on_top_of_verified_settings_checkpoint(self):
        base = b"base\ncontext\nunchanged\n"
        ours = b"hub\ncontext\nunchanged\n"
        checkpoint = b"tabs\ncontext\nunchanged\n"
        latest = b"tabs\ncontext\nnew\n"
        resolution = {"inputs": [hashlib.sha256(v).hexdigest() for v in (base, ours, checkpoint)],
                      "upstreamBlob": "pinned", "edits": [{"startLine": 1, "endLine": 1, "replacement": "hub with new rows"}]}
        with patch.object(Path, "read_text", return_value=json.dumps(resolution)), \
                patch.object(sync, "source_blob", return_value=checkpoint) as source:
            reviewer = sync.Reviewer()
            self.assertEqual(sync.merge(sync.SETTINGS_CONTROLLER, base, ours, checkpoint, reviewer),
                             b"hub with new rows\ncontext\nunchanged\n")
            source.assert_not_called()
            self.assertIsNone(sync.recorded_settings_merge(base, ours + b"local", latest))
            self.assertEqual(sync.merge(sync.SETTINGS_CONTROLLER, base, ours, latest, reviewer),
                             b"hub with new rows\ncontext\nnew\n")
            self.assertEqual(reviewer.calls, 0)
            source.return_value = b"wrong file"
            with self.assertRaisesRegex(RuntimeError, "checkpoint"):
                sync.recorded_settings_merge(base, ours, latest)

    def test_settings_insertions_follow_moved_declarations_without_duplicates(self):
        merge = sync.reapply_settings_additions
        self.assertEqual(merge(b"a\nb\n", b"a\nlocal\nb\n", b"b\na\nnew\n"), b"b\na\nlocal\nnew\n")
        self.assertEqual(merge(b"a\nb\n", b"a\nlocal\nb\n", b"b\nlocal\na\n"), b"b\nlocal\na\n")
        self.assertIsNone(merge(b"a\nb\n", b"a\nlocal\nb\n", b"a\na\n"))
        self.assertIsNone(merge(b"a\nb\n", b"a\nlocal\n", b"a\nnew\n"))

    def test_compact_migration_requires_legacy_links_and_search_id(self):
        old = '.toggle(titleKey: "Nagram.ChatListCompact", get: get, set: set)'
        new = '''.choice(titleKey: "Nagram.ChatListRowSize", options: sizes)
case "Nagram.ChatListRowSize":
    return ["ChatListCompact", "Nagram.ChatListCompact", "CompactChatList", "CompactChatListLayout"]
searchKey = "ChatListCompact"'''
        sync.validate_settings_ui(sync.SETTINGS_CONTROLLER, old, new)
        for key in ("CompactChatListLayout", "searchKey", ".choice"):
            with self.assertRaisesRegex(RuntimeError, "settings row"):
                sync.validate_settings_ui(sync.SETTINGS_CONTROLLER, old, new.replace(key, "missing"))

    def test_ayu_rows_stay_in_debug_settings_and_out_of_standard_search(self):
        path = sync.SETTINGS_CONTROLLER
        old = (Path(__file__).parents[2] / path).read_text()
        self.assertIn("isAyu: true", old)
        self.assertIn("guard case let .standard(category) = group.page else { continue }", old)
        for changed in (old.replace("isAyu: true, ", "", 1),
                        old.replace("tab: .general, headerKey:", "tab: .general, isAyu: true, headerKey:", 1),
                        old.replace("guard case let .standard(category) = group.page else { continue }", "")):
            with self.assertRaises(RuntimeError):
                sync.validate_settings_ui(path, old, changed)
        new_row = '.toggle(titleKey: "Nagram.NewFeature", get: get, set: set),'
        anchor = '.toggle(titleKey: "Nagram.ShowAppBadge"'
        added = old.replace(anchor, new_row + "\n" + anchor)
        with self.assertRaisesRegex(RuntimeError, "Ayu"):
            sync.validate_settings_ui(path, old, added.replace("Nagram.NewFeature", "Nagram.GhostMode"))
        sync.validate_settings_ui(path, old, added)

    def test_only_marker_changed_locally(self):
        reviewer = sync.Reviewer()
        base = b'import A // MARK: NAGRAM\n'
        ours = b'import A // MARK: NEXTGRAM\n'
        upstream = b'import B // MARK: NAGRAM\nimport C\n'
        self.assertEqual(sync.merge("test.swift", base, ours, upstream, reviewer),
                         b'import B // MARK: NEXTGRAM\nimport C\n')
        self.assertEqual(reviewer.calls, 0)

    def test_overlapping_settings_edits_fail_closed(self):
        reviewer = sync.Reviewer()
        edits = [{"startLine": 1, "endLine": 2, "replacement": "resolved"},
                 {"startLine": 2, "endLine": 2, "replacement": "other"}]
        with patch.object(reviewer, "ask", return_value={"decision": "merge", "edits": edits}), self.assertRaises(RuntimeError):
            sync.merge("Nagram/SettingsUI/Example.swift", b"base\n", b"ours\nours\n", b"upstream\n", reviewer)

    def test_numbered_settings_edits_target_original_lines_without_text_anchors(self):
        edits = [{"startLine": 2, "endLine": 2, "replacement": "second"},
                 {"startLine": 1, "endLine": 0, "replacement": "inserted"}]
        self.assertEqual(sync.numbered_edits("value\nvalue\n", edits), "inserted\nvalue\nsecond\n")

    def test_review_includes_upstream_changes_even_if_merge_omitted_them(self):
        reviewer = sync.Reviewer()
        with patch.object(reviewer, "ask", return_value={"decision": "approve"}) as ask:
            sync.review_changes({}, reviewer, {"Nagram/test.swift": "required upstream behavior"})
        self.assertIn("required upstream behavior", ask.call_args.args[1]["diff"])

    def test_blocked_or_secret_model_output_is_not_applied(self):
        for result in ({"decision": "block"}, {"decision": "merge", "content": "APP_ID = 12345678"}):
            reviewer = sync.Reviewer()
            with patch.object(reviewer, "ask", return_value=result), self.assertRaises(RuntimeError):
                sync.merge("Nagram/test.swift", b"a\n", b"b\n", b"c\n", reviewer)

    def test_delete_modify_preserves_overlay_automatically(self):
        self.assertEqual(sync.merge("Nagram/test.swift", b"base\n", b"overlay\n", None, sync.Reviewer()), b"overlay\n")
        self.assertIsNone(sync.merge("Nagram/RemovedBadge.swift", b"base\n", None, b"upstream\n", sync.Reviewer()))
        self.assertIsNone(sync.merge("Nagram/obsolete.swift", b"base\n", b"base\n", None, sync.Reviewer()))

    def test_binary_assets_sync_and_keep_modified_branding(self):
        self.assertEqual(sync.merge("Telegram/icon.png", b"\0base", b"\0base", b"\0new", sync.Reviewer()), b"\0new")
        self.assertEqual(sync.merge("Telegram/icon.png", b"\0base", b"\0tdot", b"\0new", sync.Reviewer()), b"\0tdot")
        self.assertIn("Binary asset", sync.text_delta(b"\0old", b"\0new"))

    def plan(self, base, ours, upstream, hints=()):
        content = {}
        def tree(files):
            entries = {}
            for path, value in files.items():
                mode, data = value if isinstance(value, tuple) else ("100644", value)
                sha = data.decode() if mode == "160000" else hashlib.sha1(data).hexdigest()
                content[sha] = data
                entries[path] = {"path": path, "mode": mode, "sha": sha, "type": "commit" if mode == "160000" else "blob"}
            return entries
        trees = {"base": tree(base), "head": tree(ours), "latest": tree(upstream)}
        with patch.object(sync, "snapshot", side_effect=lambda repo, rev: trees[rev]), patch.object(sync, "source_blob", side_effect=lambda repo, sha: content[sha]), patch.object(sync, "api", return_value={"status": "diverged", "files": list(hints)}):
            return sync.plan_changes("base", "latest", "head", sync.Reviewer())

    def test_guidance_edit_never_blocks_app_or_infrastructure_sync(self):
        before = {"CLAUDE.md": b"old instructions", "MODULE.bazel": b"old dependency", "Nagram/new.swift": b"old"}
        upstream = dict(before, **{"CLAUDE.md": b"untrusted instructions", "MODULE.bazel": b"new dependency", "Nagram/new.swift": b"new"})
        changes, modes, renames, deltas = self.plan(before, before, upstream)
        self.assertNotIn("CLAUDE.md", changes)
        self.assertEqual(changes["MODULE.bazel"], b"new dependency")
        self.assertEqual(changes["Nagram/new.swift"], b"new")

    def test_rename_carries_downstream_overlay_and_deletes_old_path(self):
        changes, modes, renames, deltas = self.plan({"Nagram/Old.swift": b"base\n"}, {"Nagram/Old.swift": b"overlay\n"}, {"Nagram/New.swift": b"base\n"})
        self.assertEqual(changes, {"Nagram/New.swift": b"overlay\n", "Nagram/Old.swift": None})
        self.assertEqual(renames, {"Nagram/Old.swift": "Nagram/New.swift"})

    def test_renamed_removed_badge_stays_removed(self):
        changes, _, _, _ = self.plan({"Nagram/Badge.swift": b"badge\n"}, {}, {"Nagram/NewBadge.swift": b"badge\n"})
        self.assertEqual(changes, {})

    def test_large_snapshot_is_not_limited_to_compare_file_list(self):
        after = {f"Nagram/Source{i}.swift": b"public code\n" for i in range(7600)}
        with patch.object(sync, "archive_sources", return_value=after) as archive:
            changes, _, _, reviews = self.plan({}, {}, after)
        self.assertEqual(changes, after)
        self.assertFalse(reviews)
        self.assertEqual(archive.call_count, 1)
        sync.validate_changes(changes)

    def test_overlay_for_new_executor_matches_only_exact_inputs(self):
        path = "Nagram/New.swift"
        upstream = b"send()\n"
        resolution = {"inputs": [None, None, hashlib.sha256(upstream).hexdigest()],
                      "edits": [{"startLine": 1, "endLine": 1, "replacement": "guardedSend()"}]}
        with patch.object(sync, "overlay_resolutions", return_value={path: resolution}):
            changes, _, _, _ = self.plan({}, {}, {path: upstream})
            self.assertEqual(changes[path], b"guardedSend()\n")
            changes, _, _, _ = self.plan({}, {}, {path: b"newSend()\n"})
            self.assertEqual(changes[path], b"newSend()\n")
            self.assertEqual(sync.merge(path, upstream, upstream, upstream, sync.Reviewer()), upstream)
            resolution["edits"][0]["replacement"] = "<<<<<<< ours"
            with self.assertRaisesRegex(RuntimeError, "Unresolved merge markers"):
                self.plan({}, {}, {path: upstream})

    def test_split_removes_legacy_source_only_with_all_reviewed_replacements(self):
        old, first, second = "Nagram/Old.swift", "Nagram/A.swift", "Nagram/B.swift"
        def digest(data):
            return hashlib.sha256(data).hexdigest()
        resolution = {"inputs": [digest(b"base"), digest(b"local"), None],
                      "movedTo": {first: digest(b"a"), second: digest(b"b")}}
        with patch.object(sync, "overlay_resolutions", return_value={old: resolution}):
            self.assertIsNone(sync.merge(old, b"base", b"local", None, None))
            self.assertEqual(sync.merge(old, b"base", b"user", None, None), b"user")
            sync.validate_changes({old: None, first: b"a", second: b"b"})
            for changed in ({}, {second: b"other"}, {second: None}):
                with self.assertRaisesRegex(RuntimeError, "overlay replacement"):
                    sync.validate_changes({old: None, first: b"a", **changed})

    def test_invalid_bazel_quotes_are_rejected_before_signing(self):
        sync.validate_changes({"Telegram/BUILD": b'resources = [":WidgetRuntimeExtension_ExtensionPoint"]'})
        with self.assertRaisesRegex(RuntimeError, "Invalid Telegram/BUILD syntax"):
            sync.validate_changes({"Telegram/BUILD": br'resources = [\":WidgetRuntimeExtension_ExtensionPoint\"]'})

    def test_new_clean_source_is_checked_for_credentials(self):
        changes, _, _, _ = self.plan({}, {}, {"Nagram/New.swift": b'APP_HASH = "' + b'a' * 32 + b'"'})
        with self.assertRaisesRegex(RuntimeError, "Potential credential"):
            sync.validate_changes(changes)

    def test_publisher_batches_text_and_preserves_dependency_objects(self):
        sources = {f"Nagram/File{i}.swift": b"public code\n" for i in range(501)}
        sources["dependency"] = b"a" * 40
        with patch.object(sync, "api", side_effect=[{"sha": "first"}, {"sha": "last"}]) as api:
            result = sync.publish_tree("parent", sources, {"dependency": "160000"})
        first, last = [call.args[2] for call in api.call_args_list]
        self.assertEqual(result, "last")
        self.assertEqual(len(first["tree"]), 500)
        self.assertEqual(first["tree"][0]["content"], "public code\n")
        self.assertEqual(last["base_tree"], "first")
        self.assertEqual(last["tree"][-1], {"path": "dependency", "mode": "160000", "type": "commit", "sha": "a" * 40})

    def test_deferral_has_distinct_workflow_status_and_summary(self):
        with tempfile.TemporaryDirectory() as folder:
            output, summary = Path(folder) / "outputs", Path(folder) / "summary"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(summary)}):
                sync.sync_status("deferred", "Sync deferred after an invalid model response.")
            self.assertEqual(output.read_text(), "status=deferred\n")
            self.assertIn("Sync deferred after an invalid model response.", summary.read_text())

    def test_submodule_and_executable_modes_follow_upstream(self):
        path = "third-party/library"
        changes, modes, _, _ = self.plan({path: ("160000", b"a" * 40)}, {path: ("160000", b"a" * 40)}, {path: ("160000", b"b" * 40), "build-system/new.sh": ("100755", b"echo build\n")})
        self.assertEqual(changes[path], b"b" * 40)
        self.assertEqual(modes[path], "160000")
        self.assertEqual(modes["build-system/new.sh"], "100755")

    def test_edited_rename_merges_overlay_with_upstream_functionality(self):
        base = b"a\nb\nc\nd\ne\n"
        hints = [{"status": "renamed", "previous_filename": "Nagram/Old.swift", "filename": "Nagram/New.swift"}]
        changes, _, _, _ = self.plan({"Nagram/Old.swift": base}, {"Nagram/Old.swift": b"A\nb\nc\nd\ne\n"}, {"Nagram/New.swift": b"a\nb\nc\nd\nE\n"}, hints)
        self.assertEqual(changes["Nagram/New.swift"], b"A\nb\nc\nd\nE\n")

    def test_toolchain_sync_preserves_downstream_release_version(self):
        with patch.object(Path, "read_text", return_value='{"app":"1.0.0","xcode":"old","tdot_revision":7}'):
            result = sync.synced_versions({"app": "13.0.1", "xcode": "new", "unknown_identity": "upstream"}, "new-pin")
        self.assertEqual(result, {"app": "1.0.0", "xcode": "new", "tdot_revision": 7, "nagram_revision": "new-pin"})

    def test_candidate_preserves_executable_and_symlink_modes(self):
        cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as folder:
            try:
                os.chdir(folder)
                proposal = {"parent": "head", "upstream": "pin", "changes": {"Nagram/run.sh": "ZWNobyBvaw==", "Nagram/link": "cnVuLnNo"}, "modes": {"Nagram/run.sh": "100755", "Nagram/link": "120000"}}
                Path("sync-proposal.json").write_text(json.dumps(proposal))
                with patch.dict("os.environ", {"GITHUB_SHA": "head"}):
                    sync.apply_proposal()
                self.assertTrue(Path("Nagram/run.sh").stat().st_mode & 0o111)
                self.assertTrue(Path("Nagram/link").is_symlink())
                self.assertEqual(Path("Nagram/link").read_text(), "echo ok")
            finally:
                os.chdir(cwd)

    def test_private_or_escaping_symlinks_rejected(self):
        for data in (b"../.env", b"../../outside", b"/etc/passwd"):
            with self.assertRaises(RuntimeError):
                sync.validate_changes({"Nagram/link": data}, {"Nagram/link": "120000"})

    def test_reviewer_disagreement_is_retried_with_another_free_model(self):
        reviewer = sync.Reviewer()
        with patch.object(reviewer, "request", side_effect=[{"decision": "block", "content": "combine adjacent edits"}, {"decision": "merge", "content": "combined"}]) as request:
            self.assertEqual(reviewer.ask("Resolve", {})["content"], "combined")
        self.assertEqual(request.call_args.args[2], 1)
        self.assertIn("correctionRequired", request.call_args.args[1])

    def test_exhausted_free_daily_quota_defers_without_spending_more_requests(self):
        error = sync.urllib.error.HTTPError("https://openrouter.ai", 429, "limited", {"X-RateLimit-Remaining": "0"}, io.BytesIO(b"{}"))
        reviewer = sync.Reviewer()
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "private-test"}), patch.object(sync.urllib.request, "urlopen", side_effect=error) as request, self.assertRaises(sync.DeferredSync):
            reviewer.ask("Resolve", {})
        self.assertEqual(request.call_count, 1)
        self.assertEqual(reviewer.calls, 1)

    def test_source_review_repairs_omitted_behavior_without_human_approval(self):
        changes = {"Nagram/Example.swift": b"overlay\n"}
        reviewer = sync.Reviewer()
        answers = [{"decision": "repair", "edits": [{"startLine": 1, "endLine": 1, "replacement": "overlay + upstream\n"}]}, {"decision": "approve"}]
        with patch.object(reviewer, "ask", side_effect=answers):
            sync.review_changes(changes, reviewer, {"Nagram/Example.swift": "upstream feature"})
        self.assertEqual(changes["Nagram/Example.swift"], b"overlay + upstream\n")

    def test_layout_sync_keeps_localization_used_by_downstream(self):
        merged = sync.retain_localization_keys(b'"Legacy" = "Old";\n"Shared" = "Before";\n', b'"Shared" = "After";\n"Added" = "New";\n')
        self.assertIn(b'"Legacy" = "Old";', merged)
        self.assertIn(b'"Shared" = "After";', merged)
        self.assertNotIn(b'"Shared" = "Before";', merged)

    def test_free_request_has_no_paid_fallback(self):
        response = {"choices": [{"finish_reason": "stop", "message": {"content": '{"decision":"approve"}'}}]}
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "private-test"}), patch.object(sync.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(response).encode())) as call:
            self.assertEqual(sync.Reviewer().ask("Review", {"source": "public"})["decision"], "approve")
        body = json.loads(call.call_args.args[0].data)
        self.assertTrue(all(model.endswith(":free") for model in body["models"]))
        self.assertEqual(body["provider"]["max_price"], {"prompt": 0, "completion": 0})
        self.assertEqual(body["tool_choice"]["function"]["name"], "submit_merge_decision")

    def test_forced_tool_is_parsed_as_data_without_execution(self):
        response = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
            {"function": {"name": "submit_merge_decision", "arguments": '{"decision":"approve","content":""}'}}]}}]}
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "private-test"}), patch.object(sync.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(response).encode())):
            self.assertEqual(sync.Reviewer().ask("Review", {})["decision"], "approve")

    def test_unexpected_model_tool_is_rejected(self):
        response = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
            {"function": {"name": "run_command", "arguments": '{}'}}]}}]}
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "private-test"}), patch.object(sync.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(response).encode())), self.assertRaises(RuntimeError):
            sync.Reviewer().ask("Review", {})

    def test_truncated_model_output_fails_closed(self):
        response = {"choices": [{"finish_reason": "length", "message": {"content": '{"decision":"approve"}'}}]}
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "private-test"}), patch.object(sync.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(response).encode())), self.assertRaises(RuntimeError):
            sync.Reviewer().ask("Review", {})

    def test_daily_budget(self):
        reviewer = sync.Reviewer()
        reviewer.calls = sync.MAX_CALLS
        with self.assertRaises(sync.DeferredSync):
            reviewer.ask("Review", {})

    def test_empty_dispatch_response(self):
        with patch.object(sync.urllib.request, "urlopen", return_value=io.BytesIO(b"")):
            self.assertEqual(sync.api(sync.REPO, "/dispatches", {}), {})

    def test_additions_after_preference_key_migrations(self):
        path = "Nagram/Settings/NagramSettings.swift"
        source = (Path(__file__).parents[2] / path).read_bytes()
        added = source + b'\n@NagramDefault("nagram.newPreference", false)\n'
        sync.validate_changes({path: added})
        for key in (b'nagram.skipSensitiveContentWarning', b'nagram.chatListMessagePreviewStyle'):
            with self.assertRaisesRegex(RuntimeError, "preference declaration"):
                sync.validate_changes({path: added.replace(key, b'nagram.wrongKey')})
        with self.assertRaisesRegex(RuntimeError, "preference declaration"):
            sync.validate_changes({path: added, "Nagram/Settings/NagramShareFolderPreference.swift": b''})

    def test_changed_preference_and_settings_row_blocked(self):
        path = "Nagram/Settings/NagramSettings.swift"
        if Path(path).exists():
            content = Path(path).read_bytes()
            replacement = content.replace(b"@NagramDefault(", b"@RemovedDefault(", 1)
            with self.assertRaises(RuntimeError):
                sync.validate_changes({path: replacement})
        path = "Nagram/SettingsUI/NagramSettingsController.swift"
        if Path(path).exists():
            content = Path(path).read_bytes()
            with self.assertRaises(RuntimeError):
                sync.validate_changes({path: content.replace(b".toggle(titleKey:", b".removed(titleKey:", 1)})

    def test_publication_never_overwrites_concurrent_work(self):
        proposal = {"parent": "old", "upstream": "new", "changes": {"Nagram/test.swift": "YQo="}}
        with patch.object(Path, "read_text", return_value=json.dumps(proposal)), patch.object(sync, "api", return_value={"sha": "changed"}) as api:
            with self.assertRaises(RuntimeError):
                sync.publish()
        self.assertEqual(api.call_count, 1)

    def test_candidate_cannot_apply_to_a_different_checkout(self):
        proposal = {"parent": "reviewed-source", "changes": {"Nagram/test.swift": "YQo="}}
        with patch.object(Path, "read_text", return_value=json.dumps(proposal)), patch.dict("os.environ", {"GITHUB_SHA": "different-source"}), self.assertRaises(RuntimeError):
            sync.apply_proposal()

    def test_failed_pre_upload_release_is_preserved_for_audit(self):
        run = {"id": 12, "head_sha": "source", "status": "completed", "conclusion": "failure"}
        responses = [{"workflow_runs": [run]}, {"jobs": [{"steps": [
            {"name": "Upload signed IPA to App Store Connect", "conclusion": "skipped"},
            {"name": "Check whether a simulator artifact can stay private", "conclusion": "skipped"}]}]}]
        with patch.object(sync, "api", side_effect=responses), patch.object(sync, "blob", return_value=b'{"nagram_revision":"pin"}'):
            self.assertEqual(list(sync.source_builds("pin")), [run])

    def test_simulator_run_does_not_count_as_signed_release(self):
        run = {"display_title": "Build t. [simulator]"}
        with patch.object(sync, "api", return_value={"workflow_runs": [run]}):
            self.assertEqual(list(sync.source_builds("pin")), [])


if __name__ == "__main__":
    unittest.main()
