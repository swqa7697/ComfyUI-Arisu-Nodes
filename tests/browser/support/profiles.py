"""Drive shared profile setup and direct generation with an isolated settings store."""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Page, Route, expect

from src.arisu_nodes.common.paths import CONFIG_NAME, CONFIG_TEMPLATE
from src.arisu_nodes.minimax_h3.agent_activity import ApiActivity, Operations
from src.arisu_nodes.minimax_h3.agent_backends import Profiles
from tests.browser.support.director import edit_segment
from tests.browser.support.harness import ARTIFACTS, DRAFT, WORKBENCH, FixtureServer, add_node, contained, screenshot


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
        operations = Operations()
        approved = 0
        cancelled = False

        def local_model(identifier: str, options: Dict[str, Any]) -> Dict[str, Any]:
            model = next(item for item in native["models"] if item["id"] == identifier)
            return {**model, "model": model["label"], "options": options}

        profiles.native = SimpleNamespace(resolve=local_model, catalog=lambda: native)

        def target(options: Dict[str, Any]) -> Dict[str, Any]:
            selected = profiles.resolve(options)
            if options["agent"] == "api":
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
            nonlocal approved, cancelled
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
                    selected = profiles.resolve({"agent": "api", "selection_id": data["id"], "revision": data["revision"]})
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
            elif action == "generate":
                server.generation_requests.append(data)
                options = data["options"]
                operations.begin_logs(options["agent"], "generate", "synthetic")
                stage = data.get("director", {}).get("task", "prompt")
                count = {"plan": 3, "refine": 2, "prompt": 1}[stage]
                if options.get("writer"):
                    count = 1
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
                approved = 0
                cancelled = False
                route.fulfill(json={"id": "synthetic"})
            elif action.startswith("jobs/synthetic"):
                assert request.headers["x-arisu-owner"] == server.generation_requests[-1]["owner"]
                options = server.generation_requests[-1]["options"]
                writer = options.get("writer", {})
                if "agent" not in writer:
                    writer = {**{k: v for k, v in options.items() if k not in ("effort", "writer")}, **writer}
                backend = writer["agent"] if approved else options["agent"]
                status = {"backend": backend, "cross_backend": writer["agent"] != options["agent"]}
                if action.endswith("/approve"):
                    assert data["revision"] == ("writers" if approved else "first")
                    approved += 1
                    route.fulfill(json={"accepted": True})
                elif "/preview/" in action:
                    route.fulfill(body=server.png, content_type="image/png")
                elif cancelled:
                    route.fulfill(json={"state": "cancelled"})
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
                    route.fulfill(json={**status, "state": "awaiting_approval", "review": review, "phase": review["stage"]})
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
                if "job" in query and request.headers.get("x-arisu-owner") == server.generation_requests[-1]["owner"]:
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
            # Finish the owner's release before tearing down the isolated request handlers.
            with page.expect_response("**/arisu/workbench/release") as released:
                page.evaluate("window.comfyAPI.app.app.graph.clear()")
            assert released.value.request.post_data_json["owner"] == server.generation_requests[-1]["owner"]
        finally:
            page.unroute(pattern, handle)
