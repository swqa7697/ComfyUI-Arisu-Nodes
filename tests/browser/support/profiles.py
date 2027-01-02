"""Drive shared profile setup and direct generation with an isolated settings store."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Page, Route, expect

from src.arisu_nodes.common.paths import CONFIG_NAME, CONFIG_TEMPLATE
from src.arisu_nodes.minimax_h3.agent_activity import ApiActivity, Operations
from src.arisu_nodes.minimax_h3.agent_backends import Profiles
from tests.browser.support.director import edit_segment
from tests.browser.support.harness import ARTIFACTS, DRAFT, STUDIO, WORKBENCH, FixtureServer, add_node, contained, screenshot


def inspect_voice_review(page: Page, name: str, film_id: str, server: FixtureServer, profiles: Profiles):
    """Analyze and save a clip on its own, then choose which traits to deliver for writing."""
    director = page.locator(".arisu-director")
    setup = director.get_by_role("button", name="Film Setup", exact=True)
    film = page.get_by_role("dialog", name="Film Setup")
    audio = director.get_by_role("button", name="Audio Analysis", exact=True)
    expect(audio).to_have_count(0)
    setup.click()
    height = film.evaluate("d => d.offsetHeight")
    page.keyboard.press("Escape")
    library = director.get_by_role("button", name="Asset Library", exact=True)
    library.click()
    page.get_by_role("button", name="Browse assets", exact=True).click()
    page.locator("dialog[open] .arisu-browser-file").filter(has_text="sound.wav").click()
    page.locator("dialog.arisu-clip").get_by_role("button", name="Apply", exact=True).click()
    note = page.get_by_label("Asset Notes", exact=True)
    note.fill("The heroine's voice.")
    service_picker = page.get_by_label("Audio service", exact=True)
    expect(service_picker).to_have_count(0)
    page.keyboard.press("Escape")
    expect(audio).to_be_in_viewport()
    edit_segment(page, "Assets & Skill")
    page.get_by_label("Segment Writing Skill").select_option("bundled:with-ref")
    page.get_by_label("Bind an asset", exact=True).select_option(label="sound.wav")
    edit_segment(page, "Revise Prompt")
    request_text = page.get_by_label("What should change in segment 1?")
    revision = "She shouts a warning in alarm."
    request_text.fill(revision)
    refine = page.get_by_role("button", name="Refine current segment")
    expect(refine).to_be_enabled()
    request_text.clear()
    service_picker.select_option("manage")
    settings = page.locator("dialog.arisu-agents.management")
    settings.get_by_role("button", name="Add profile").click()
    for key, value in {
        "Display name": "Voice studio",
        "Base URL": "https://audio.example.org/v1",
        "Model ID": "voice-model",
        "Currency": "USD",
        "Price per minute": "0.12",
    }.items():
        settings.get_by_label(key, exact=True).fill(value)
    settings.get_by_label("Stream responses", exact=True).check()
    contained(page, ".arisu-agents .profiles")
    settings.locator(".profiles").evaluate("el => el.scrollTop = 0")
    screenshot(page, name, "audio-editor")
    with page.expect_request("**/arisu/workbench/profiles") as created:
        settings.get_by_role("button", name="Save profile").click()
    expect(settings.get_by_role("button", name="Use profile")).to_be_visible()
    screenshot(page, name, "audio-profiles")
    test = settings.get_by_role("button", name="Test", exact=True)
    test.click()
    expect(settings.get_by_role("button", name="Cancel")).to_be_focused()
    page.keyboard.press("Enter")
    expect(test).to_be_focused()
    test.press("Enter")
    expect(settings).to_contain_text("https://audio.example.org/v1/chat/completions")
    expect(settings).to_contain_text("USD 0.12")
    contained(page, ".arisu-agents .profiles")
    screenshot(page, name, "audio-test")
    run = settings.get_by_role("button", name="Run test")
    pending = []
    action = "**/arisu/workbench/action"
    page.route(action, pending.append, times=1)
    with page.expect_request(action):
        run.click()
    expect(run).to_be_disabled()
    cancel = settings.get_by_role("button", name="Cancel")
    expect(cancel).to_be_enabled()
    screenshot(page, name, "audio-test-pending")
    cancel.click()
    expect(test).to_be_focused()
    pending.pop().abort()
    test.press("Enter")
    run.click()
    expect(test).to_be_focused()
    expect(settings.locator(".profiles [role=status]")).to_contain_text("18")
    screenshot(page, name, "audio-test-result")
    settings.get_by_role("button", name="Use profile").click()
    analyze = page.get_by_role("button", name="Analyze audio", exact=True)
    expect(analyze).to_be_enabled()
    request_text.fill(revision)
    for label in ("Director Agent", "Writer Agent"):
        expect(page.get_by_label(label, exact=True)).not_to_contain_text("Voice studio")
    analyze.scroll_into_view_if_needed()
    screenshot(page, name, "audio-selection")
    prior = json.loads(server.draft())["segment"]["prompt"]
    writing_jobs = len(server.generation_requests)
    film_json = "id => window.comfyAPI.app.app.graph.getNodeById(id).serialize().widgets_values[0]"
    original = page.evaluate(film_json, film_id)
    with page.expect_response("**/arisu/workbench/analyze-audio") as submitted:
        analyze.click()
    analysis = submitted.value.request.post_data_json
    dialog = page.locator("dialog.delivery[open]")
    expect(dialog).to_contain_text("https://audio.example.org/v1/chat/completions")
    checkbox = dialog.get_by_label("Upload sound.wav")
    expect(checkbox).to_be_checked()
    expect(dialog.locator("footer")).to_contain_text("USD 0.01")
    contained(page, "dialog.delivery")
    screenshot(page, name, "audio-upload")
    checkbox.press("Space")
    expect(dialog.get_by_role("button", name="Continue without upload")).to_be_enabled()
    page.keyboard.press("Escape")
    reopen = director.get_by_role("button", name="Review audio", exact=True)
    expect(reopen).to_be_focused()
    reopen.press("Enter")
    expect(checkbox).not_to_be_checked()
    checkbox.check()
    dialog.get_by_role("button", name="Approve upload").click()
    activity_button = director.get_by_role("button", name="Audio Activity")
    activity_button.click()
    activity = page.get_by_role("dialog", name="Audio Activity")
    expect(activity.locator(".log-analysis")).to_contain_text("Checking the speaker")
    expect(activity.locator(".log-analysis")).to_contain_text("phrase endings")
    expect(director.get_by_role("button", name="Review analysis", include_hidden=True)).to_have_count(1)
    expect(dialog).to_have_count(0)
    contained(page, "dialog.audio-activity")
    screenshot(page, name, "audio-activity")
    page.keyboard.press("Escape")
    done = dialog.get_by_role("button", name="Done", exact=True)
    expect(done).to_be_visible()
    approve = dialog.get_by_role("button", name="Approve and generate")
    expect(approve).to_have_count(0)
    expect(dialog.get_by_label("Use sample delivery")).to_have_count(0)
    dialog.get_by_label("Accent", exact=True).fill("Sichuan accent")
    dialog.get_by_label("Texture", exact=True).fill("slightly husky")
    expect(done).to_be_disabled()
    log = dialog.get_by_role("button", name="Audio Activity")
    log.press("Enter")
    expect(activity.locator(".log-analysis")).to_contain_text("phrase endings")
    activity.get_by_role("button", name="Close").click()
    expect(log).to_be_focused()
    # Reopen on the same turn, before the browser delivers the old dialog's close event.
    director.get_by_role("button", name="Review analysis", include_hidden=True).evaluate(
        """button => { document.querySelector('dialog.delivery[open]').close(); button.click(); }"""
    )
    expect(dialog.get_by_label("Texture", exact=True)).to_have_value("slightly husky")
    expect(done).to_be_disabled()
    update = dialog.get_by_role("button", name="Update preview")
    update.click()
    expect(done).to_be_enabled()
    contained(page, "dialog.delivery .review-body")
    dialog.locator(".voice-card").evaluate("card => card.scrollIntoView({block:'center'})")
    screenshot(page, name, "audio-result")
    serialized = page.evaluate("id=>JSON.stringify(window.comfyAPI.app.app.graph.getNodeById(id).serialize())", film_id)
    assert "slightly husky" not in serialized and "moderate" not in serialized and "voice_profile" not in serialized
    assert "audio.example.org" not in serialized and "voice-model" not in serialized and "Checking the speaker" not in serialized
    dialog.get_by_role("button", name="Save analysis result", exact=True).click()
    expect(dialog.get_by_role("button", name="Analysis saved", exact=True)).to_be_disabled()
    saved_voices = "id => window.comfyAPI.app.app.graph.getNodeById(id).serialize().properties.arisuVoiceProfiles"
    (result,) = page.evaluate(saved_voices, film_id)
    assert result["speaking_style"]["accent"] == "Sichuan accent" and result["observed_delivery"]["emotion"] == "relief"
    assert result["voice_profile"]["texture"] == "slightly husky" and result["observed_delivery"]["tone"] == "calm"
    done.click()
    expect(director.locator(".status")).to_contain_text("Audio review finished")
    activity_button.press("Enter")
    expect(activity.locator(".log-analysis")).to_contain_text("phrase endings")
    page.keyboard.press("Escape")
    expect(activity_button).to_be_focused()
    assert len(server.generation_requests) == writing_jobs
    assert page.evaluate(film_json, film_id) == original

    # Analysis opens directly from the node. Only the writing choice belongs in Film Setup.
    expect(audio).to_be_in_viewport()
    screenshot(page, name, "director-audio")
    setup.click()
    use_saved = page.get_by_label("Use saved analysis")
    expect(use_saved).to_be_checked()
    expect(service_picker).to_have_count(0)
    assert film.evaluate("d => d.offsetHeight") == height
    assert film.locator(".dialog-body").evaluate("body => body.scrollHeight <= body.clientHeight + 1")
    screenshot(page, name, "film-audio")
    use_saved.press("Space")
    page.keyboard.press("Escape")
    audio.press("Enter")
    expect(film).to_have_count(0)
    expect(service_picker).to_be_focused()
    saved_panel = page.locator("details.saved-voices")
    expect(saved_panel).to_contain_text("slightly husky")
    contained(page, "dialog.audio-analysis")
    screenshot(page, name, "director-audio-results")
    service_picker.select_option("")
    expect(service_picker).to_be_focused()
    expect(page.get_by_role("button", name="Review saved analysis")).to_be_enabled()
    page.keyboard.press("Escape")
    expect(audio).to_be_focused()
    setup.click()
    expect(use_saved).not_to_be_checked()
    use_saved.check()
    page.keyboard.press("Escape")
    director.get_by_role("button", name="Review Draft").click()
    expect(page.locator(".arisu-film-review .prompts")).to_contain_text(prior)
    page.keyboard.press("Escape")
    edit_segment(page, "Revise Prompt")
    expect(request_text).to_have_value(revision)
    expect(use_saved).to_be_checked()

    # Hold the first job poll until Audio Analysis is open.
    def open_audio_before_review(route: Route):
        audio.click()
        route.fallback()

    page.route("**/arisu/workbench/jobs/synthetic", open_audio_before_review, times=1)
    refine.click()
    review_inputs = director.get_by_role("button", name="Review inputs", include_hidden=True)
    expect(review_inputs).to_have_count(1)
    expect(service_picker).to_be_focused()
    expect(dialog).to_have_count(0)
    page.keyboard.press("Escape")
    preview = dialog.locator(".voice-preview")
    expect(preview).to_contain_text("warm")
    screenshot(page, name, "audio-deferred-review")
    # A review the user already dismissed must stay closed.
    page.keyboard.press("Escape")
    audio.click()
    page.keyboard.press("Escape")
    expect(audio).to_be_focused()
    expect(dialog).to_have_count(0)
    review_inputs.click()
    expect(preview).to_contain_text("poised")
    expect(preview).to_contain_text("Mandarin")
    expect(preview).to_contain_text("slightly husky")
    expect(preview).to_contain_text("Sichuan accent")
    expect(preview).not_to_contain_text("moderate")
    expect(preview).not_to_contain_text("relief")
    previous = server.generation_requests[-1]
    assert previous["submission_id"] != analysis["submission_id"]
    assert previous["options"]["audio_analysis"] == {"mode": "voice_profile", "saved": [result]}
    dialog.get_by_label("Use sample delivery").check()
    dialog.get_by_label("Pace · moderate").check()
    expect(approve).to_be_disabled()
    update.click()
    expect(preview).to_contain_text("moderate")
    expect(preview).not_to_contain_text("calm")
    contained(page, "dialog.delivery .review-body")
    dialog.locator(".voice-card").evaluate("card => card.scrollIntoView({block:'center'})")
    screenshot(page, name, "audio-review")
    approve.click()
    expect(dialog).to_contain_text("Segment writers (1)")
    expect(dialog.locator("li .voice-preview")).to_contain_text("moderate")
    expect(dialog.locator("li .voice-preview")).to_contain_text("Sichuan accent")
    approve.click()
    expect(director.locator(".status")).to_contain_text("Output ready")
    library.click()
    expect(note).to_have_value("The heroine's voice.")
    expect(service_picker).to_have_count(0)
    expect(saved_panel).to_have_count(0)
    page.keyboard.press("Escape")
    # Undo clearing the service separately from saving the analysis.
    page.evaluate("() => window.comfyAPI.app.app.extensionManager.workflow.activeWorkflow.changeTracker.undo()")
    audio.click()
    expect(service_picker).to_have_value(analysis["options"]["selection_id"])
    page.keyboard.press("Escape")
    page.evaluate("() => window.comfyAPI.app.app.extensionManager.workflow.activeWorkflow.changeTracker.undo()")
    assert not page.evaluate(saved_voices, film_id)
    library.click()
    expect(note).to_have_value("The heroine's voice.")
    page.keyboard.press("Escape")
    page.evaluate("() => window.comfyAPI.app.app.extensionManager.workflow.activeWorkflow.changeTracker.redo()")
    assert page.evaluate(saved_voices, film_id) == [result]

    # Release the old session. Only the saved workflow can supply the selection and traits.
    saved = page.evaluate("() => window.comfyAPI.app.app.graph.serialize()")
    records = next(node["properties"]["arisuVoiceProfiles"] for node in saved["nodes"] if str(node["id"]) == str(film_id))
    incomplete = {key: value for key, value in result.items() if key != "speaking_style"}
    incomplete.update(sample_id="b" * 64, start=(result["start"] + result["end"]) / 2)
    records.insert(0, incomplete)
    with page.expect_response("**/arisu/workbench/release") as released:
        page.evaluate("window.comfyAPI.app.app.graph.clear()")
    assert released.value.request.post_data_json["owner"] == previous["owner"]
    page.evaluate(
        """async saved => {
            const app = window.comfyAPI.app.app;
            await app.loadGraphData(saved, true, true, app.extensionManager.workflow.activeWorkflow);
        }""",
        saved,
    )
    edit_segment(page, "Revise Prompt")
    service = analysis["options"]
    expect(service_picker).to_have_value(service["selection_id"])
    # The shared status cache can outlast the first Director poll after reload.
    with page.expect_response("**/arisu/workbench/status"):
        profiles.change(
            {"action": "delete", "kind": "audio", "id": service["selection_id"], "revision": service["revision"], "confirm": True}
        )
        request_text.fill("She whispers a new line.")
    expect(use_saved).to_be_checked()
    expect(service_picker).not_to_contain_text("Voice studio")
    expect(service_picker).to_have_value("")
    expect(refine).to_be_enabled()
    expect(saved_panel.locator("strong")).to_have_count(2)
    expect(saved_panel.locator("strong").first).to_be_visible()
    expect(saved_panel).to_contain_text("slightly husky")
    expect(saved_panel).to_contain_text("calm")
    expect(saved_panel).to_contain_text("Sichuan accent")
    expect(saved_panel).to_contain_text("relief")
    saved_panel.scroll_into_view_if_needed()
    contained(page, "details.saved-voices")
    screenshot(page, name, "audio-mixed")
    refine.click()
    expect(dialog.get_by_label("Texture", exact=True)).to_have_value("slightly husky")
    expect(dialog.get_by_label("Accent", exact=True)).to_have_value("Sichuan accent")
    expect(dialog.get_by_label("Use sample delivery")).not_to_be_checked()
    expect(preview).to_contain_text("Sichuan accent")
    expect(preview).not_to_contain_text("relief")
    expect(preview).not_to_contain_text("moderate")
    request = server.generation_requests[-1]
    assert request["owner"] != previous["owner"]
    assert request["options"]["audio_analysis"] == {"mode": "voice_profile", "saved": [result]}
    contained(page, "dialog.delivery .review-body")
    dialog.locator(".voice-card").evaluate("card => card.scrollIntoView({block:'center'})")
    screenshot(page, name, "audio-reuse")
    dialog.get_by_role("button", name="Cancel job").click()
    expect(director.locator(".status")).to_contain_text("Generation cancelled")
    assert page.evaluate(saved_voices, film_id) == [incomplete, result]
    edit_segment(page, "Revise Prompt")
    saved_panel.get_by_role("button", name="Remove saved analysis").first.press("Enter")
    assert page.evaluate(saved_voices, film_id) == [result]
    expect(saved_panel.locator("strong")).to_be_visible()
    saved_panel.scroll_into_view_if_needed()
    screenshot(page, name, "audio-saved")
    saved_panel.get_by_role("button", name="Remove saved analysis").click()
    page.keyboard.press("Escape")
    assert not page.evaluate(saved_voices, film_id)
    library.click()
    expect(note).to_have_value("The heroine's voice.")
    page.keyboard.press("Escape")

    # A Prompt node uses the same dialog with its own Studio clip and workflow records.
    studio_id = add_node(page, STUDIO, clear=False)
    page.get_by_role("button", name="Browse References…").click()
    page.locator("dialog[open] .arisu-browser-file").filter(has_text="sound.wav").click()
    page.locator("dialog.arisu-clip").get_by_role("button", name="Apply", exact=True).click()
    prompt_id = add_node(page, WORKBENCH, clear=False)
    panel = page.locator(".arisu-workbench")
    launcher = panel.get_by_role("button", name="Audio Analysis", exact=True)
    expect(launcher).to_have_count(0)
    page.evaluate(
        """([studioId, promptId, result]) => {
            const graph = window.comfyAPI.app.app.graph, prompt = graph.getNodeById(promptId), studio = graph.getNodeById(studioId);
            const resources = studio.widgets.find(w => w.name === 'resources_json');
            prompt.properties.arisuVoiceProfiles = [{...result, id: JSON.parse(resources.value).references[0].id}];
            studio.connect(0, prompt, prompt.inputs.findIndex(input => input.name === 'resources'));
        }""",
        [studio_id, prompt_id, result],
    )
    expect(launcher).to_be_in_viewport()
    prompt_note = panel.get_by_label("Notes for sound.wav")
    prompt_note.fill("A different speaker note.")
    reuse = panel.get_by_label("Use saved analysis")
    expect(reuse).to_be_checked()
    expect(service_picker).to_have_count(0)
    reuse.press("Space")
    launcher.press("Enter")
    expect(service_picker).to_be_focused()
    expect(saved_panel).to_contain_text("slightly husky")
    contained(page, "dialog.audio-analysis")
    screenshot(page, name, "prompt-audio-results")
    page.keyboard.press("Escape")
    expect(launcher).to_be_focused()
    expect(reuse).not_to_be_checked()
    reuse.press("Space")
    fields = panel.locator(".generation-fields")
    dimensions = "e => [e.clientHeight, e.scrollHeight]"
    with_result = fields.evaluate(dimensions)
    assert with_result[0] == with_result[1]
    screenshot(page, name, "prompt-audio")
    launcher.click()
    saved_panel.get_by_role("button", name="Remove saved analysis").click()
    expect(service_picker).to_be_focused()
    page.keyboard.press("Escape")
    expect(reuse).to_have_count(0)
    assert fields.evaluate(dimensions) == with_result
    expect(prompt_note).to_have_value("A different speaker note.")
    assert not page.evaluate(saved_voices, prompt_id)

    # A service can return a valid profile without sharing any reasoning.
    connection = created.value.post_data_json
    connection["profile"]["generation"]["stream"] = False
    profiles.change(connection)
    launcher.click()
    service_picker.select_option(label="Voice studio")
    analyze.click()
    dialog.get_by_role("button", name="Approve upload").click()
    expect(done).to_be_visible()
    page.keyboard.press("Escape")
    prompt_activity = panel.get_by_role("button", name="Audio Activity")
    expect(prompt_activity).to_be_in_viewport()
    screenshot(page, name, "prompt-audio-activity")
    prompt_activity.click()
    expect(activity.locator(".log-line")).to_have_count(2)
    expect(activity.locator(".log-analysis")).to_have_count(0)
    screenshot(page, name, "audio-no-reasoning")
    page.keyboard.press("Escape")
    expect(prompt_activity).to_be_focused()
    panel.get_by_role("button", name="Review analysis").click()
    dialog.get_by_role("button", name="Cancel job").click()
    expect(panel.locator(".status")).to_contain_text("Audio analysis cancelled")


def inspect_profiles(page: Page, server: FixtureServer, name: str):
    """Exercise shared API and local profiles, approval, revision and cancellation without Docker."""
    with tempfile.TemporaryDirectory(dir=ARTIFACTS) as scratch:
        directory = Path(scratch)
        (directory / CONFIG_NAME).write_text(CONFIG_TEMPLATE)
        profiles = Profiles(directory)
        native: Dict[str, Any] = {
            "models": [{"label": "local/writer", "id": "a" * 64, "revision": "a1"}],
            "controls": {
                "thinking": {"default": False},
                "type": {"options": ["first", "second"], "default": "first"},
                "output_tokens": {"min": 1, "max": 8192, "default": 1024, "step": 1},
            },
        }
        review: Dict[str, Any] = {}
        audio_request: Dict[str, Any] = {}
        audio_activity: Optional[ApiActivity] = None
        operations = Operations()
        approved = 0
        cancelled = False

        def local_model(identifier: str, options: Dict[str, Any]) -> Dict[str, Any]:
            model = next(item for item in native["models"] if item["id"] == identifier)
            return {**model, "model": model["label"], "options": options}

        profiles.native = SimpleNamespace(resolve=local_model, catalog=lambda: native)

        def audio_sample(source: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "id": source["id"],
                "name": source["path"],
                "note": source["note"],
                **source["clip"],
                "seconds": source["clip"]["end"] - source["clip"]["start"],
            }

        def voice_row(sample: Dict[str, Any], traits: Dict[str, Any], style: Dict[str, Any], delivery: Dict[str, Any]) -> Dict[str, Any]:
            kept = {key: value for key, value in traits.items() if value}
            return {
                **sample,
                "status": "ok",
                "selected": True,
                "delivery_keys": [],
                "voice_profile": traits,
                "speaking_style": style,
                "observed_delivery": delivery,
                "analysis": {
                    "version": 1,
                    "mode": "voice_profile",
                    "source_kind": "audio",
                    "source_id": sample["id"],
                    "voice_profile": kept,
                    "speaking_style": {key: value for key, value in style.items() if value},
                },
            }

        def target(options: Dict[str, Any]) -> Dict[str, Any]:
            selected = profiles.resolve(options)
            if options["agent"] in ("api", "audio"):
                return {
                    "destination": selected["base_url"] + "/" + selected["chat_path"],
                    "model": selected["model"],
                    "effort": selected["generation"].get("reasoning_effort"),
                }
            return {
                "destination": "Local ComfyUI",
                "model": selected["model"],
                "effort": "on" if selected["options"]["thinking"] else "off",
            }

        def handle(route: Route):
            nonlocal approved, cancelled, audio_request, audio_activity
            request = route.request
            action = urlsplit(request.url).path.partition("/arisu/workbench/")[2]
            data = request.post_data_json if request.method == "POST" else {}
            if action == "status":
                status = {**server.status(), "docker": False, "agents": {}, "profiles": profiles.public(native), "native": native}
                route.fulfill(json=status)
            elif action == "profiles":
                route.fulfill(json=profiles.change(data))
            elif action == "action":
                if data["action"] == "test":
                    assert data["confirm"]
                    if data["agent"] == "native":
                        model = local_model(data["id"], data["options"])
                        assert data["revision"] == model["revision"]
                        route.fulfill(json={"success": True, "usage": None})
                        return
                    selected = profiles.resolve({"agent": data["agent"], "selection_id": data["id"], "revision": data["revision"]})
                    generation = selected["generation"]
                    if generation.get("reasoning_effort") == "low":
                        usage = {"prompt_tokens": 10, "completion_tokens": generation["output_tokens"]}
                        route.fulfill(json={"success": True, "truncated": True, "usage": usage})
                    else:
                        route.fulfill(json={"success": True, "usage": {"prompt_tokens": 10, "completion_tokens": 18}})
                elif data["action"] == "refresh":
                    native["models"].append({"label": "new/shared", "id": "b" * 64, "revision": "b1"})
                    route.fulfill(json={"native": native})
                else:
                    route.fulfill(json={"models": ["suggested-model"]})
            elif action == "analyze-audio":
                audio_request = data
                operations.begin_logs("audio", "analyze-audio", "synthetic-audio")
                (source,) = data["sources"]
                notes = {"director": "The heroine's voice.", "prompt": "A different speaker note."}
                assert "prompt" not in data and "director" not in data
                assert source["kind"] == "audio" and source["note"] == notes[data["workbench"]]
                assert data["options"]["mode"] == "voice_profile"
                sample = audio_sample(source)
                sample.update(status="pending", bytes=215000, amount="0.01", currency="USD", group=1)
                review.clear()
                review.update(
                    revision="upload",
                    stage="audio",
                    expires_in=300,
                    **target({"agent": "audio", **data["options"]}),
                    images=[],
                    audio=[sample],
                )
                approved = 0
                cancelled = False
                route.fulfill(json={"id": "synthetic-audio"})
            elif action == "generate":
                server.generation_requests.append(data)
                options = data["options"]
                operations.begin_logs(options["agent"], "generate", "synthetic")
                stage = data.get("director", {}).get("task", "prompt")
                count = {"plan": 3, "refine": 2, "prompt": 1}[stage]
                if options.get("writer"):
                    count = 1
                review.clear()
                review.update(
                    revision="first",
                    expires_in=300,
                    stage=stage,
                    **target(options),
                    input_tokens=2300,
                    output_tokens=3000,
                    context_tokens=64000,
                    documents=["bundled:with-ref / SKILL.md" if stage == "prompt" else "bundled:sequence-director / SKILL.md"],
                    notes=True,
                    previous_prompt=False,
                    prepared=3,
                    images=[{"id": "first", "role": "motion", "timestamp": 0}, {"id": "last", "role": "motion", "timestamp": 1.5}],
                    max_images=2,
                    calls={"expected": count, "maximum": count},
                    estimate=None,
                )
                if selection := options.get("audio_analysis"):
                    assert stage == "refine" and selection["mode"] == "voice_profile"
                    review.update(images=[], prepared=0)
                    film = json.loads(data["prompt"][data["node_id"]]["inputs"]["film_json"])
                    (asset,) = film["assets"]
                    assert asset["kind"] == "audio" and film["segments"][0]["bindings"][0]["asset_id"] == asset["id"]
                    sample = audio_sample(asset)
                    (result,) = selection["saved"]
                    assert result["id"] == sample["id"] and result["sample_id"] == "a" * 64
                    sample["saved"] = True
                    review["audio"] = [voice_row(sample, result["voice_profile"], result["speaking_style"], result["observed_delivery"])]
                approved = 0
                cancelled = False
                route.fulfill(json={"id": "synthetic"})
            elif action.startswith("jobs/synthetic"):
                analyzing = action.split("/")[1] == "synthetic-audio"
                submission = audio_request if analyzing else server.generation_requests[-1]
                assert request.headers["x-arisu-owner"] == submission["owner"]
                options = {"agent": "audio"} if analyzing else submission["options"]
                writer = options.get("writer", {})
                if "agent" not in writer:
                    writer = {**{k: v for k, v in options.items() if k not in ("effort", "writer")}, **writer}
                backend = writer["agent"] if approved else options["agent"]
                status = {"backend": backend, "cross_backend": writer["agent"] != options["agent"]}
                if "audio" in review:
                    sample = review["audio"][0]
                    calls = int(analyzing and review["stage"] == "audio_result")
                    status["audio"] = {
                        "calls_started": calls,
                        "calls_completed": calls,
                        "maximum_calls": calls,
                        "seconds": sample["seconds"] * calls,
                        "usage": {"cost": sample["amount"], "currency": sample["currency"]} if calls else {},
                        "uncertain": False,
                    }
                if review["stage"] == "audio" and action.endswith("/approve"):
                    sample = review["audio"][0]
                    assert data == {"revision": "upload", "audio_ids": [sample["id"]]}
                    operations.log("[progress] Clip 1 · call 1 of 1")
                    audio_activity = ApiActivity(operations, "", 1, reasoning_only=True)
                    if profiles.resolve({"agent": "audio", **submission["options"]})["generation"]["stream"]:
                        audio_activity.add("analysis", "Checking the speaker’s pitch and articulation.")
                        audio_activity.flush()
                    else:
                        audio_activity.flush(final=True)
                        audio_activity = None
                    traits = {"pitch": None, "timbre": "warm", "texture": "husky", "resonance": None}
                    style = {
                        "vocal_character": "poised",
                        "articulation": "crisp",
                        "prosody": "light rising cadence",
                        "language": "Mandarin",
                        "dialect": None,
                        "accent": "soft retroflexes",
                    }
                    delivery = {"pace": "moderate", "tone": "calm", "emotion": "relief", "intensity": "soft"}
                    review.update(stage="audio_result", revision="first", audio=[voice_row(sample, traits, style, delivery)])
                    route.fulfill(json={"accepted": True})
                elif action.endswith("/review-audio"):
                    row = review["audio"][0]
                    (edit,) = data["edits"]
                    assert data["revision"] == "first" and edit["id"] == row["id"]
                    assert edit["delivery_keys"] == ([] if analyzing else ["pace"])
                    assert edit["voice_profile"]["texture"] == "slightly husky"
                    assert edit["speaking_style"]["accent"] == "Sichuan accent" and edit["speaking_style"]["dialect"] is None
                    row.update(edit)
                    row["analysis"]["voice_profile"]["texture"] = "slightly husky"
                    row["analysis"]["speaking_style"]["accent"] = edit["speaking_style"]["accent"]
                    if not analyzing:
                        row["analysis"]["observed_delivery"] = {"pace": "moderate"}
                    review["revision"] = "edited"
                    route.fulfill(json={"review": review})
                elif action.endswith("/check-audio"):
                    row = review["audio"][0]
                    assert data == {"revision": "edited", "id": row["id"]}
                    result = {key: row[key] for key in ("id", "start", "end", "voice_profile", "speaking_style", "observed_delivery")}
                    route.fulfill(json={"accepted": True, "result": {"version": 1, "sample_id": "a" * 64, **result}})
                elif action.endswith("/approve"):
                    if analyzing:
                        assert data == {"revision": "edited"}
                    else:
                        assert data["revision"] == ("writers" if approved else review["revision"])
                    approved += 1
                    route.fulfill(json={"accepted": True})
                elif "/preview/" in action:
                    route.fulfill(body=server.png, content_type="image/png")
                elif cancelled:
                    route.fulfill(json={"state": "cancelled"})
                elif analyzing and audio_activity:
                    status["audio"]["calls_completed"] = 0
                    route.fulfill(json={**status, "state": "generating", "phase": "audio"})
                elif approved and analyzing:
                    route.fulfill(json={**status, "state": "complete", "draft": ""})
                elif approved == 1 and review["stage"] in ("plan", "refine"):
                    writers = [
                        {"id": "launch", "skill": "bundled:with-ref", "prepared": 3, "selected": 2, "images": ["last", "first"]},
                        {"id": "follow", "skill": "bundled:no-ref", "prepared": 0, "selected": 0, "images": []},
                    ]
                    if review["stage"] == "refine":
                        writers = writers[:1]
                    revised = {
                        **review,
                        **target(writer),
                        "calls": {"expected": 1 + len(writers), "maximum": 1 + len(writers)},
                        "revision": "writers",
                        "stage": "write",
                        "segments": writers,
                        "documents": [writer["skill"] + " / SKILL.md" for writer in writers],
                    }
                    if "audio" in revised:
                        row = revised.pop("audio")[0]
                        writers[0].update(prepared=0, selected=0, images=[])
                        writers[0]["audio"] = [{key: row[key] for key in ("id", "note", "analysis")}]
                    route.fulfill(
                        json={
                            "state": "awaiting_revised_approval",
                            **status,
                            "review": revised,
                            "phase": "write",
                            "calls_started": 1,
                            "calls_completed": 1,
                        }
                    )
                elif not approved:
                    phase = "audio" if analyzing else review["stage"]
                    route.fulfill(json={**status, "state": "awaiting_approval", "review": review, "phase": phase})
                else:
                    calls = {"plan": 3, "refine": 2, "prompt": 1}[review["stage"]]
                    if backend == "api" and not operations.logs:
                        activity = ApiActivity(operations, "", calls)
                        activity.add("analysis", "Check the boat's direction.")
                        activity.add("agent", server.draft())
                        activity.flush(final=True)
                    route.fulfill(
                        json={
                            "state": "complete",
                            **status,
                            "draft": server.draft(),
                            "calls_started": calls,
                            "calls_completed": calls,
                            "usage": {"prompt_tokens": 215, "completion_tokens": 85},
                        }
                    )
            elif action == "release":
                cancelled = True
                route.fulfill(json={"released": True})
            elif action == "logs":
                query = parse_qs(urlsplit(request.url).query)
                if query.get("job") == ["synthetic-audio"]:
                    assert request.headers["x-arisu-owner"] == audio_request["owner"]
                    # Keep the call open through the first poll to exercise the live viewer.
                    if audio_activity and int(query["cursor"][0]):
                        audio_activity.add("analysis", " I hear clear consonants and a slight rise at phrase endings.")
                        audio_activity.flush(final=True)
                        audio_activity = None
                    route.fulfill(json=operations.read_logs(query.get("session", [""])[0], int(query["cursor"][0]), "synthetic-audio"))
                elif "job" in query and request.headers.get("x-arisu-owner") == server.generation_requests[-1]["owner"]:
                    route.fulfill(json=operations.read_logs(query.get("session", [""])[0], int(query["cursor"][0]), query["job"][0]))
                else:
                    route.fulfill(json={"session": "", "cursor": 0, "lines": []})
            else:
                route.fallback()

        pattern = "**/arisu/workbench/**"
        page.route(pattern, handle)
        try:
            page.reload()
            page.wait_for_function("!!window.LiteGraph?.registered_node_types.ArisuMiniMaxH3PromptWorkbench")
            node_id = add_node(page, WORKBENCH)
            panel = page.locator(".arisu-workbench")
            generate = panel.get_by_role("button", name="Generate Prompt")
            expect(generate).to_be_disabled()
            panel.get_by_label("Finalized Prompt", exact=True).fill("Original")
            agent = panel.get_by_label("Agent", exact=True)
            agent.select_option("manage-api")
            settings = page.locator("dialog.arisu-agents.management")
            first = settings.get_by_role("article").filter(has_text="Studio 1")
            second = settings.get_by_role("article").filter(has_text="Studio 2")
            for index in (1, 2):
                settings.get_by_role("button", name="Add profile").click()
                field = settings.get_by_label
                expect(field("Display name")).to_be_focused()
                expect(field("Base URL")).to_have_value("")
                expect(field("Model ID")).to_have_value("")
                for key, value in {
                    "Display name": f"Studio {index}",
                    "Base URL": f"https://api{index}.example.org/studio/v{index}",
                    "Model ID": f"manual-{index}",
                    "Context window (tokens)": "64000",
                    "Output limit (tokens)": "6000",
                    "Requested tokens": "3000",
                    "Request limit (bytes)": "16777216",
                }.items():
                    field(key, exact=True).fill(value)
                field("Send images").check()
                field("Image limit").fill("2")
                field("WebP").check()
                if index == 2:
                    field("Chat path").fill("run")
                    field("Reasoning effort").select_option("low")
                    field("Models path").fill("list")
                    field("Authentication").select_option("header")
                    field("Header name").fill("X-API-Key")
                    field("Currency").fill("USD")
                    field("Input per million").fill("1")
                    field("Output per million").fill("2")
                    field("Stream responses").check()
                    contained(page, ".arisu-agents .profiles")
                    settings.locator(".profiles").evaluate("el=>el.scrollTop=0")
                    screenshot(page, name, "api-editor")
                settings.get_by_role("button", name="Save profile").click()
                expect(first if index == 1 else second).to_be_visible()
            expect(first).to_contain_text("Cost unavailable")
            expect(second).to_contain_text("Key required")
            second.get_by_role("button", name="Duplicate").click()
            duplicate = settings.get_by_role("article").filter(has_text="Studio 2 (copy)")
            expect(duplicate).to_contain_text("Key required")
            duplicate.get_by_role("button", name="Delete").click()
            settings.get_by_role("button", name="Delete profile").click()
            expect(duplicate).to_have_count(0)
            first.get_by_role("button", name="Test").click()
            expect(settings).to_contain_text("https://api1.example.org/studio/v1/chat/completions")
            settings.get_by_role("button", name="Run test").click()
            expect(settings).to_contain_text("Test complete")
            second.get_by_role("button", name="Edit").click()
            expect(settings.get_by_label("API key", exact=True)).to_have_value("")
            expect(settings.get_by_label("Reasoning effort")).to_have_value("low")
            settings.get_by_label("Authentication").select_option("none")
            settings.get_by_role("button", name="Back").click()
            second.get_by_role("button", name="Edit").click()
            settings.get_by_label("Authentication").select_option("none")
            settings.get_by_role("button", name="Save profile").click()
            second.get_by_role("button", name="Edit").click()
            settings.get_by_role("button", name="Fetch models").click()
            expect(settings.get_by_label("Model suggestions")).to_be_visible()
            expect(settings.get_by_label("Model ID")).to_have_value("manual-2")
            settings.get_by_label("Model suggestions").select_option("suggested-model")
            settings.get_by_label("Models path").fill("")
            for key in ("Currency", "Input per million", "Output per million"):
                settings.get_by_label(key).fill("")
            settings.get_by_role("button", name="Save profile").click()
            expect(second).to_contain_text("suggested-model")
            expect(second).to_contain_text("Cost unavailable")
            screenshot(page, name, "api-profiles")
            second.get_by_role("button", name="Test").click()
            expect(settings).to_contain_text("3000")
            expect(settings).to_contain_text("low")
            screenshot(page, name, "api-test")
            settings.get_by_role("button", name="Run test").click()
            expect(settings.locator(".profiles [role=status]")).to_contain_text("3000")
            screenshot(page, name, "api-truncated")
            second.get_by_role("button", name="Edit").click()
            settings.get_by_label("Reasoning effort").select_option("")
            settings.get_by_role("button", name="Save profile").click()
            second.get_by_role("button", name="Edit").click()
            expect(settings.get_by_label("Reasoning effort")).to_have_value("")
            settings.get_by_role("button", name="Back").click()
            first.get_by_role("button", name="Use profile").click()
            expect(generate).to_be_enabled()
            generate.click()
            delivery = page.locator("dialog.delivery")
            expect(delivery).to_contain_text("https://api1.example.org/studio/v1/chat/completions")
            expect(delivery).to_contain_text("Cost unavailable")
            expect(delivery.locator("img")).to_have_count(2)
            delivery.locator("summary").click()
            contained(page, "dialog.delivery")
            screenshot(page, name, "approval")
            page.keyboard.press("Escape")
            expect(panel.get_by_role("button", name="Review inputs")).to_be_focused()
            panel.get_by_role("button", name="Review inputs").press("Enter")
            delivery.get_by_role("button", name="Approve and generate").click()
            expect(panel.locator(".status")).to_contain_text("215 input")
            expect(panel.get_by_label("Finalized Prompt")).to_have_value("Original")
            panel.get_by_role("button", name="Generation Results").click()
            results = page.get_by_role("dialog", name="Generation Results")
            results.get_by_role("tab", name="Activity").click()
            expect(results.locator(".log-analysis")).to_contain_text("Check the boat's direction.")
            page.keyboard.press("Escape")
            panel.get_by_role("button", name="Apply Output").click()
            expect(panel.get_by_label("Finalized Prompt")).to_have_value(DRAFT)
            serialized = page.evaluate("id=>JSON.stringify(window.comfyAPI.app.app.graph.getNodeById(id).serialize())", node_id)
            assert server.generation_requests[-1]["owner"] not in serialized and "example.org" not in serialized
            expect(agent.locator('option[value^="native:"]')).to_have_count(0)
            agent.select_option("manage-native")
            settings.get_by_role("button", name="Refresh").click()
            expect(settings).to_contain_text("2 installed models")
            settings.get_by_role("button", name="Add profile").click()
            settings.get_by_label("Installed model").select_option(label="new/shared")
            settings.get_by_label("Type", exact=True).select_option("second")
            screenshot(page, name, "native-options")
            settings.get_by_role("button", name="Save profile").click()
            expect(settings.get_by_label("Display name")).to_be_focused()
            settings.get_by_label("Display name").fill("Storyboard")
            test = settings.get_by_role("button", name="Test model")
            test.click()
            settings.get_by_role("button", name="Cancel").click()
            expect(test).to_be_focused()
            test.press("Enter")
            settings.get_by_role("button", name="Run test").click()
            expect(settings.get_by_label("Display name")).to_have_value("Storyboard")
            expect(settings.get_by_label("Type", exact=True)).to_have_value("second")
            expect(agent.locator('option[value^="native:"]')).to_have_count(0)
            settings.get_by_role("button", name="Save profile").click()
            local = settings.get_by_role("article").filter(has_text="Storyboard")
            expect(local).to_be_visible()
            screenshot(page, name, "native-profiles")
            local.get_by_role("button", name="Use profile").click()
            expect(agent).to_be_focused()
            expect(agent.locator('option[value^="native:"]')).to_have_count(1)
            generate.click()
            expect(delivery).to_contain_text("new/shared")
            options = server.generation_requests[-1]["options"]
            assert "native_options" not in options and profiles.resolve(options)["options"]["type"] == "second"
            delivery.get_by_role("button", name="Cancel job").click()
            expect(panel.locator(".status")).to_contain_text("Generation cancelled")
            film_id = add_node(page, "ArisuMiniMaxH3DirectorWorkbench")
            director = page.locator(".arisu-director")
            director.get_by_role("button", name="Film Setup").click()
            picker = page.get_by_label("Director Agent", exact=True)
            picker.select_option(label="API · Studio 2")
            writer = page.get_by_label("Writer Agent", exact=True)
            expect(writer).to_have_value("")
            for role in (picker, writer):
                expect(role.locator('option[value^="native:"]')).to_have_count(1)
                expect(role.locator('option[value^="manage-"]')).to_have_count(0)
            director_value = picker.input_value()
            manage = page.get_by_role("dialog", name="Film Setup").get_by_role("button", name="Settings", exact=True)
            manage.click()
            settings.get_by_role("tab", name="API Profiles").click()
            expect(second).to_be_visible()
            expect(settings.get_by_role("button", name="Use profile")).to_have_count(0)
            settings.get_by_role("tab", name="Local Models").click()
            expect(local).to_be_visible()
            expect(settings.get_by_role("button", name="Use profile")).to_have_count(0)
            local.get_by_role("button", name="Duplicate").click()
            expect(settings.get_by_role("article")).to_have_count(2)
            page.keyboard.press("Escape")
            expect(manage).to_be_focused()
            for role in (picker, writer):
                expect(role.locator('option[value^="native:"]')).to_have_count(2)
            expect(picker).to_have_value(director_value)
            expect(writer).to_have_value("")
            plan = page.get_by_role("button", name="Plan the film")
            writer.select_option("codex")
            expect(plan).to_be_disabled()
            writer.select_option(label="API · Studio 1")
            director_effort = page.get_by_label("Director Reasoning effort")
            writer_effort = page.get_by_label("Writer Reasoning effort")
            director_effort.select_option("max")
            writer_effort.press("End")
            writer_effort.press("ArrowUp")
            writer_effort.press("ArrowUp")
            expect(writer_effort).to_be_focused()
            expect(writer_effort).to_have_value("high")
            expect(director_effort).to_have_value("max")
            page.get_by_label("Film Requirements", exact=True).fill("Follow the floating paper boat.")
            screenshot(page, name, "director-dual")
            viewport = page.viewport_size
            page.set_viewport_size({"width": 390, "height": 620})
            page.locator(".arisu-director-dialog .film-agents").evaluate("e => e.scrollIntoView({block:'start'})")
            contained(page, "dialog.arisu-director-dialog")
            expect(picker).to_be_in_viewport()
            expect(writer_effort).to_be_in_viewport()
            expect(manage).to_be_in_viewport()
            expect(plan).to_be_in_viewport()
            screenshot(page, name, "director-dual-mobile")
            page.set_viewport_size(viewport)
            plan.click()
            expect(delivery).to_contain_text("https://api2.example.org/studio/v2/run")
            expect(delivery).to_contain_text("Reasoning effort · max")
            expect(delivery.get_by_label("Call limit")).to_have_value("1")
            options = server.generation_requests[-1]["options"]
            assert options["effort"] == "max" and options["writer"]["effort"] == "high"
            serialized = page.evaluate("id=>JSON.stringify(window.comfyAPI.app.app.graph.getNodeById(id).serialize())", film_id)
            assert server.generation_requests[-1]["owner"] not in serialized and "example.org" not in serialized
            delivery.get_by_role("button", name="Approve and generate").click()
            expect(delivery).to_contain_text("Order 2, 1")
            expect(delivery).to_contain_text("https://api1.example.org/studio/v1/chat/completions")
            expect(delivery).to_contain_text("Reasoning effort · high")
            expect(delivery).to_contain_text("3 expected calls")
            screenshot(page, name, "revised-approval")
            delivery.get_by_role("button", name="Approve and generate").click()
            expect(director.locator(".status")).to_contain_text("Output ready")
            director.get_by_role("button", name="Review Draft").click()
            results.get_by_role("tab", name="Activity").click()
            expect(results.locator(".log-analysis")).to_contain_text("Check the boat's direction.")
            results.get_by_text("Agent response", exact=True).click()
            expect(results.locator(".log-content")).to_contain_text("segments")
            results.get_by_role("tab", name="Review Draft").click()
            page.get_by_role("button", name="Apply to Workbench").click()
            page.keyboard.press("Escape")
            edit_segment(page, "Revise Prompt")
            picker.select_option(label="Local · Storyboard")
            page.get_by_label("Director Thinking").select_option("on")
            expect(writer_effort).to_have_value("high")
            page.get_by_label("What should change in segment 1?").fill("Move slowly")
            screenshot(page, name, "director-dual-revision")
            page.get_by_role("button", name="Refine current segment").click()
            expect(delivery).to_contain_text("new/shared")
            expect(delivery).to_contain_text("Thinking · on")
            expect(delivery.get_by_label("Total step limit")).to_have_value("1")
            delivery.get_by_role("button", name="Approve and generate").click()
            expect(delivery).to_contain_text("Segment writers (1)")
            expect(delivery).to_contain_text("Remote API · manual-1")
            expect(delivery.get_by_label("Total step limit")).to_have_value("2")
            delivery.get_by_role("button", name="Approve and generate").click()
            expect(director.locator(".status")).to_contain_text("Output ready")
            inspect_voice_review(page, name, film_id, server, profiles)
            # Finish the owner's release before tearing down the isolated request handlers.
            with page.expect_response("**/arisu/workbench/release") as released:
                page.evaluate("window.comfyAPI.app.app.graph.clear()")
            assert released.value.request.post_data_json["owner"] == server.generation_requests[-1]["owner"]
        finally:
            page.unroute(pattern, handle)
