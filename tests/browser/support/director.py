"""Exercise Director's continuous render controls with a disposable two-take queue."""

from __future__ import annotations

import json
from typing import Any, Dict, List
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Page, Route, expect

from tests.browser.support.harness import FIXTURES, FixtureServer


def edit_segment(page: Page, section: str = "Prompt"):
    """Enter a section through the public segment editor controls."""
    if not page.get_by_role("dialog", name="Edit Segment", exact=True).count():
        page.get_by_role("button", name="Edit Segment", exact=True).click()
    page.get_by_role("tab", name=section, exact=True).click()


def inspect_draft_assets(page: Page, asset_id: str):
    """Review a bound draft while its library source is muted, reselected, removed and explicitly restored."""
    panel = page.locator(".arisu-director")
    library = page.get_by_role("dialog", name="Asset Library")
    open_library = panel.get_by_role("button", name="Asset Library")
    review = page.get_by_role("dialog", name="Generation Results")
    open_review = panel.get_by_role("button", name="Review Draft")
    apply = review.get_by_role("button", name="Apply to Workbench")

    edit_segment(page, "Revise Prompt")
    page.get_by_label("What should change in segment 2?").fill("Use the selected image for this shot.")
    with page.expect_response("**/arisu/workbench/generate"):
        page.get_by_role("button", name="Refine current segment").click()
    expect(panel.locator(".status")).to_contain_text("Output ready to apply")

    open_library.click()
    source = library.locator(f'[data-asset="{asset_id}"]')
    note = source.get_by_label("Asset Notes").input_value()
    source.get_by_role("button", name="Mute asset").click()
    source.get_by_role("button", name="Reselect asset").click()
    picker = page.locator("dialog[open] .arisu-browser-file")
    expect(picker.filter(has_text="scene-2.png")).to_be_visible()
    expect(picker.filter(has_text="sound.wav")).to_have_count(0)
    picker.filter(has_text="scene-2.png").click()
    expect(source).to_have_attribute("aria-label", "scene-2.png")
    expect(source.get_by_role("button", name="Mute asset")).to_have_attribute("aria-pressed", "true")
    expect(source.get_by_label("Asset Notes")).to_have_value(note)
    page.keyboard.press("Escape")
    open_review.click()
    expect(apply).to_be_disabled()
    expect(review.locator(".output-hint")).to_contain_text("Unmute")
    review.get_by_role("button", name="Close").click()
    open_library.click()
    source.get_by_role("button", name="Mute asset").click()
    page.keyboard.press("Escape")
    open_review.click()
    expect(apply).to_be_disabled()
    expect(review.locator(".output-hint")).to_contain_text("source has changed")
    review.get_by_role("button", name="Close").click()

    # Only the pending draft now refers to this ID. The original source can still be reselected under it.
    edit_segment(page, "Assets & Skill")
    page.get_by_role("button", name="Unbind", exact=True).click()
    page.keyboard.press("Escape")
    open_library.click()
    source.get_by_role("button", name="Remove asset").click()
    page.keyboard.press("Escape")
    open_review.click()
    expect(apply).to_be_disabled()
    expect(review.locator(".output-hint")).to_contain_text("missing asset")
    review.get_by_role("button", name="Close").click()
    open_library.click()
    library.get_by_role("button", name=f"Reselect missing asset scene.png ({asset_id})", exact=True).click()
    expect(picker.filter(has_text="scene.png")).to_be_visible()
    expect(picker.filter(has_text="sound.wav")).to_have_count(0)
    picker.filter(has_text="scene.png").click()
    expect(source).to_have_attribute("aria-label", "scene.png")
    source.get_by_label("Asset Notes").fill("Updated while reviewing the draft.")
    page.keyboard.press("Escape")
    open_review.click()
    apply.click()
    expect(review.get_by_role("button", name="Applied", exact=True)).to_be_disabled()
    review.get_by_role("button", name="Close").click()
    edit_segment(page, "Assets & Skill")
    expect(page.locator(f'.binding[data-asset="{asset_id}"] select')).to_have_value("image")
    page.keyboard.press("Escape")
    open_library.click()
    expect(source.get_by_label("Asset Notes")).to_have_value("Updated while reviewing the draft.")
    page.keyboard.press("Escape")


def inspect_render_recovery(page: Page, director_id: str, server: FixtureServer):
    """Exercise render recovery with the execution links consumed by the Director controls."""

    def node(kind: str, **inputs: Any) -> Dict[str, Any]:
        return {"class_type": kind, "inputs": inputs}

    loader, save, latent = "previous", "save_video", "save_latent"
    output = {
        director_id: node("ArisuMiniMaxH3DirectorWorkbench"),
        "hybrid": node("ArisuMiniMaxH3HybridToVideo", prompt=[director_id, 0], video_settings=[director_id, 1], resources=[director_id, 2]),
        loader: node("MiniMaxH3MotionContextLoadLatent"),
        "motion": node(
            "MiniMaxH3MotionContext",
            context_latent=[loader, 0],
            conditioning=["hybrid", 0],
            latent=["hybrid", 1],
            hold="masked",
            geiru_drop=True,
        ),
        "sampler": node("KSampler", positive=["motion", 0], latent_image=["motion", 2]),
        latent: node("MiniMaxH3MotionContextSaveLatent", latent=["sampler", 0], pin_frames=["motion", 1], geiru_drop=["motion", 3]),
        "picture": node("VAEDecode", samples=["sampler", 0]),
        "sound": node("VAEDecodeAudio", samples=["sampler", 0]),
        "trim": node(
            "MiniMaxH3MotionContextTrim", images=["picture", 0], audio=["sound", 0], trim_frames=["motion", 1], geiru_drop=["motion", 3]
        ),
        "video": node("CreateVideo", images=["trim", 0], audio=["trim", 1], fps=24),
        save: node("SaveVideo", video=["video", 0]),
    }

    jobs: List[Dict[str, Any]] = []
    history: Dict[str, Any] = {}
    files: Dict[str, Any] = {}
    fail = True
    normal_runs = []

    def submit(route: Route):
        if route.request.method != "POST":
            route.fallback()
            return
        body = route.request.post_data_json
        graph = body["prompt"]
        if graph[save]["inputs"].get("filename_prefix") == "arisu_director/manual/clip":
            normal_runs.append(graph[loader]["inputs"].copy())
            route.fulfill(json={"prompt_id": "682f6981-6acc-49a0-bfcc-a2a73be4a121", "number": 1, "node_errors": {}})
            return
        key = body["prompt_id"]
        selected = json.loads(graph[director_id]["inputs"]["film_json"])["selected"]
        workflow = body["extra_data"]["extra_pnginfo"]["workflow"]
        saved_director = next(entry for entry in workflow["nodes"] if str(entry["id"]) == director_id)
        assert saved_director["widgets_values"][0] == graph[director_id]["inputs"]["film_json"]
        subfolder = "arisu_director/" + key
        assert graph[save]["inputs"]["filename_prefix"] == graph[latent]["inputs"]["filename_prefix"] == subfolder + "/clip"
        assert set(body["partial_execution_targets"]) == {save, latent}
        jobs.append({"segment": selected, "previous": graph[loader]["inputs"], "id": key})
        success = selected != "follow" or not fail
        history[key] = {
            "status": {"status_str": "success" if success else "error", "completed": success},
            "outputs": {
                save: {"images": [{"type": "output", "subfolder": subfolder, "filename": "clip_00001_.mp4"}]},
                latent: {"latents": [{"type": "output", "subfolder": subfolder, "filename": "clip_00001.safetensors"}]},
            },
        }
        if success:
            files[key] = {"video": True, "latent": True}
        route.fulfill(json={"prompt_id": key})

    def check_history(route: Route):
        key = route.request.url.rsplit("/", 1)[1]
        route.fulfill(json={key: history[key]} if key in history else {})

    def check_file(route: Route):
        key = parse_qs(urlsplit(route.request.url).query)["take"][0]
        route.fulfill(json=files.get(key, {}))

    page.route("**/api/prompt", submit)
    page.route("**/api/history/*", check_history)
    page.route("**/api/arisu/resources/director-take?*", check_file)
    page.evaluate(
        """async graph => {
        const {app}=await import('/scripts/app.js'), {api}=await import('/scripts/api.js');
        const toPrompt=app.graphToPrompt, fetch=api.fetchApi;
        window.restoreDirectorFixture=()=>{app.graphToPrompt=toPrompt;api.fetchApi=fetch;};
        app.graphToPrompt=async()=>({output:graph, workflow:app.graph.serialize()});
        api.fetchApi=async function(path,...rest) {
            const result=await fetch.call(this,path,...rest);
            if(path==='/prompt' && window.dropDirectorResponse) {
                window.dropDirectorResponse=false;
                throw Error('Connection lost after submission');
            }
            return result;
        };
    }""",
        output,
    )
    try:
        first = page.locator(".segment-card").filter(has_text="Launch the paper boat")
        second = page.locator(".segment-card").filter(has_text="Follow the boat")
        first.click()
        remaining = page.get_by_role("button", name="Render remaining segments", exact=True)
        current = page.get_by_role("button", name="Render current segment", exact=True)
        status = page.locator(".arisu-director .status")
        remaining.click()
        expect(status).to_contain_text("Retry segment “follow”")
        expect(first).to_contain_text("Rendered")
        expect(second).to_contain_text("Pending")
        saved = jobs[0]["id"]
        assert jobs[0]["previous"]["clip_index"] == 0
        fail = False
        remaining.click()
        expect(second).to_contain_text("Rendered")
        assert [job["segment"] for job in jobs] == ["launch", "follow", "follow"]
        assert jobs[2]["previous"]["latent_path"] == f"arisu_director/{saved}/clip_00001.safetensors"
        remaining.click()
        expect(remaining).to_be_enabled()
        assert len(jobs) == 3
        second.click()
        page.evaluate(
            """async ([id, save]) => {
              const {app} = await import('/scripts/app.js'), {api} = await import('/scripts/api.js');
              const node = app.graph.getNodeById(id);
              node.properties.arisuDirectorTemplate = true;
              const {output} = await app.graphToPrompt();
              output[id].inputs.film_json = node.widgets.find(widget => widget.name === 'film_json').value;
              output[save].inputs.filename_prefix = 'arisu_director/manual/clip';
              await api.queuePrompt(0, {output, workflow: app.graph.serialize()});
              delete node.properties.arisuDirectorTemplate;
            }""",
            [director_id, save],
        )
        assert len(normal_runs) == 1 and normal_runs[0]["latent_path"] == jobs[2]["previous"]["latent_path"]
        # Resume the continuation from the take recorded in the saved workflow.
        page.evaluate(
            """async () => {
                const app = window.comfyAPI.app.app;
                await app.loadGraphData(app.graph.serialize(), true, true, app.extensionManager.workflow.activeWorkflow);
            }"""
        )
        # The delivered video is sufficient to revise the continuation after its latent is removed.
        files[saved].pop("latent")
        edit_segment(page, "Revise Prompt")
        revision = page.get_by_role("dialog", name="Edit Segment", exact=True)
        unavailable = revision.get_by_text("Using the film plan. Previous tail frames are unavailable.", exact=True)
        expect(revision.get_by_text("Tail frames from segment 1 are available for this revision.", exact=True)).to_be_visible()
        instructions = revision.get_by_label("What should change in segment 2?", exact=True)
        instructions.fill("Match the bow position in the preceding take.")
        submit_revision = revision.get_by_role("button", name="Refine current segment", exact=True)
        with page.expect_response("**/arisu/workbench/generate"):
            submit_revision.click()
        expect(status).to_contain_text("Output ready to apply")
        refinement = server.generation_requests[-1]
        assert refinement["director"]["predecessor"] == {
            "project": "",
            "take": saved,
            "video": "clip_00001_.mp4",
            "segment": "launch",
        }
        assert set(refinement["prompt"]) == {refinement["node_id"]}
        assert set(refinement["prompt"][refinement["node_id"]]["inputs"]) == {"film_json"}
        edit_segment(page, "Revise Prompt")
        expect(instructions).to_have_value("")
        expect(revision.get_by_text("Tail frames from segment 1 are available for this revision.", exact=True)).to_be_visible()
        # The footage can disappear while the editor is open. Submission must recheck it and fall back to the film.
        del files[saved]["video"]
        instructions.fill("Continue from the planned closing pose.")
        with page.expect_response("**/arisu/workbench/generate"):
            submit_revision.click()
        expect(status).to_contain_text("Output ready to apply")
        fallback = server.generation_requests[-1]
        assert "predecessor" not in fallback["director"]
        assert set(fallback["prompt"]) == {fallback["node_id"]}
        edit_segment(page, "Revise Prompt")
        expect(unavailable).to_be_visible()
        page.keyboard.press("Escape")
        second.click()
        current.click()
        expect(status).to_contain_text("current take or saved latent is unavailable")
        assert len(jobs) == 3
        first.click()
        page.evaluate("window.dropDirectorResponse=true")
        current.click()
        expect(status).to_contain_text("Connection lost after submission")
        current.click()
        expect(second).to_contain_text("Needs rerender")
        expect(first).to_contain_text("Rendered")
        assert len(jobs) == 4 and jobs[-1]["id"] != saved
    finally:
        # Later revisions can still inspect the predecessor saved by this render.
        server.director_takes.update(files)
        page.evaluate("window.restoreDirectorFixture()")
        page.unroute("**/api/prompt", submit)
        page.unroute("**/api/history/*", check_history)
        page.unroute("**/api/arisu/resources/director-take?*", check_file)


def inspect_project_render(page: Page, server: FixtureServer, director_id: str):
    """Render the film through Save Video Segment into a project, then lose one latent.

    The saver's project comes from a wired Path Builder, so takes go to ``<project>/director/<take>``.
    The receipts stay on the node afterwards for the assembly import.
    """

    def node(kind: str, **inputs: Any) -> Dict[str, Any]:
        return {"class_type": kind, "inputs": inputs}

    save = page.evaluate(
        """id => {
            const {graph} = window.comfyAPI.app.app, director = graph.getNodeById(id);
            const saver = LiteGraph.createNode('ArisuSaveVideoSegment');
            graph.add(saver);
            saver.pos = [director.pos[0] + director.size[0] + 40, director.pos[1]];
            return String(saver.id);
        }""",
        director_id,
    )
    loader, latent, project = "previous", "save_latent", "films/night shoot"
    output = {
        director_id: node("ArisuMiniMaxH3DirectorWorkbench"),
        "hybrid": node("ArisuMiniMaxH3HybridToVideo", prompt=[director_id, 0], video_settings=[director_id, 1], resources=[director_id, 2]),
        loader: node("MiniMaxH3MotionContextLoadLatent"),
        "motion": node(
            "MiniMaxH3MotionContext",
            context_latent=[loader, 0],
            conditioning=["hybrid", 0],
            latent=["hybrid", 1],
            hold="masked",
            geiru_drop=True,
        ),
        "sampler": node("KSampler", positive=["motion", 0], latent_image=["motion", 2]),
        latent: node(
            "MiniMaxH3MotionContextSaveLatent",
            latent=["sampler", 0],
            pin_frames=["motion", 1],
            prompt=[director_id, 0],
            geiru_drop=["motion", 3],
        ),
        "picture": node("VAEDecode", samples=["sampler", 0]),
        "sound": node("VAEDecodeAudio", samples=["sampler", 0]),
        "trim": node(
            "MiniMaxH3MotionContextTrim", images=["picture", 0], audio=["sound", 0], trim_frames=["motion", 1], geiru_drop=["motion", 3]
        ),
        "video": node("CreateVideo", images=["trim", 0], audio=["trim", 1], fps=24),
        "paths": node("ArisuPathBuilder", segment_1="films", segment_2=" night shoot/"),
        save: node(
            "ArisuSaveVideoSegment",
            video=["video", 0],
            project_prefix=["paths", 0],
            clip_name="clip",
            codec="h264",
            crf=18,
            take_context="",
        ),
    }
    jobs: List[Dict[str, Any]] = []
    history: Dict[str, Any] = {}
    files: Dict[str, Any] = {}
    asked: List[Dict[str, List[str]]] = []
    waiting: Dict[str, Route] = {}

    def submit(route: Route):
        if route.request.method != "POST":
            route.fallback()
            return
        body = route.request.post_data_json
        graph, key = body["prompt"], body["prompt_id"]
        subfolder = f"{project}/director/{key}"
        # Both output nodes save their own artifact under the same take.
        assert set(body["partial_execution_targets"]) == {save, latent}
        assert set(graph[save]["inputs"]) == set(output[save]["inputs"])
        assert graph[save]["inputs"]["project_prefix"] == project
        assert graph[latent]["inputs"] == {**output[latent]["inputs"], "filename_prefix": subfolder + "/clip", "clip_index": 1}
        jobs.append({"id": key, "previous": graph[loader]["inputs"], "context": json.loads(graph[save]["inputs"]["take_context"])})
        history[key] = {
            "status": {"status_str": "success", "completed": True},
            "outputs": {
                save: {"images": [{"type": "output", "subfolder": subfolder, "filename": "clip.mp4"}], "animated": [True]},
                latent: {"latents": [{"type": "output", "subfolder": subfolder, "filename": "clip_00001.safetensors"}]},
            },
        }
        files[key] = {"video": True, "latent": True}
        route.fulfill(json={"prompt_id": key})

    def check_history(route: Route):
        key = route.request.url.rsplit("/", 1)[1]
        waiting[key] = route

    def check_file(route: Route):
        query = parse_qs(urlsplit(route.request.url).query)
        asked.append(query)
        route.fulfill(json=files.get(query["take"][0], {}))

    page.route("**/api/prompt", submit)
    page.route("**/api/history/*", check_history)
    page.route("**/api/arisu/resources/director-take?*", check_file)
    page.route("**/view?*filename=clip.mp4*", lambda route: route.fulfill(path=FIXTURES / "clip.webm", content_type="video/webm"))
    page.evaluate(
        """async graph => {
        const {app}=await import('/scripts/app.js');
        const toPrompt=app.graphToPrompt;
        window.directorProjectGraph=graph;
        window.restoreDirectorFixture=()=>{app.graphToPrompt=toPrompt;};
        app.graphToPrompt=async()=>({output:graph, workflow:app.graph.serialize()});
    }""",
        output,
    )
    try:
        first = page.locator(".segment-card").filter(has_text="Launch the paper boat")
        second = page.locator(".segment-card").filter(has_text="Follow the boat")
        first.click()
        next_history = "**/api/history/*"
        with page.expect_request(next_history) as pending:
            page.get_by_role("button", name="Render remaining segments", exact=True).click()
        for index in range(2):
            key = pending.value.url.rsplit("/", 1)[1]
            output_ui = history[key]["outputs"][save]
            page.evaluate(
                """async ([prompt_id, id]) => {
                    const {app} = await import('/scripts/app.js'), {api} = await import('/scripts/api.js');
                    app.canvas.centerOnNode(app.graph.getNodeById(id));
                    api.dispatchCustomEvent('execution_start', {prompt_id});
                    api.dispatchCustomEvent('executing', id);
                    const running = {prompt_id, node_id: id, display_node_id: id, value: 1, max: 4, state: 'running'};
                    api.dispatchCustomEvent('progress_state', {prompt_id, nodes: {[id]: running}});
                }""",
                [key, save],
            )
            page.wait_for_function(
                """id => {
                    const app = window.comfyAPI.app.app, saver = app.graph.getNodeById(id);
                    return app.runningNodeId === id && app.progress?.value === 1 && saver.strokeStyles.running.call(saver);
                }""",
                arg=save,
            )
            page.evaluate(
                """async ([prompt_id, node, output]) => {
                    const {api} = await import('/scripts/api.js');
                    api.dispatchCustomEvent('executed', {prompt_id, node, display_node: node, output});
                    api.dispatchCustomEvent('executing', null);
                }""",
                [key, save, output_ui],
            )
            # The stock canvas preview must load this take's video on the actual saver.
            page.wait_for_function(
                """([id, dir]) => {
                    const saver = window.comfyAPI.app.app.graph.getNodeById(id);
                    const video = saver.videoContainer?.querySelector('video');
                    return video?.videoWidth && new URL(video.currentSrc).searchParams.get('subfolder') === dir;
                }""",
                arg=[save, output_ui["images"][0]["subfolder"]],
            )
            page.evaluate(
                """async prompt_id => (await import('/scripts/api.js')).api.dispatchCustomEvent('execution_success', {prompt_id})""",
                key,
            )
            if index == 0:
                with page.expect_request(next_history) as pending:
                    waiting.pop(key).fulfill(json={key: history[key]})
            else:
                waiting.pop(key).fulfill(json={key: history[key]})
        page.evaluate("id => { const app = window.comfyAPI.app.app; app.canvas.centerOnNode(app.graph.getNodeById(id)); }", director_id)
        expect(first).to_contain_text("Rendered")
        expect(second).to_contain_text("Rendered")
        assert len(jobs) == 2
        launch, follow = jobs
        for order, shot in enumerate(jobs, 1):
            identity = shot["context"].pop("identity")
            assert identity["order"] == order and len(identity["uid"]) == 36 and identity["title"]
            server.video_segments[shot["id"]] = {**shot["context"], "identity": identity, "created": "2026-11-27T12:04:00Z"}
            server.video_directed.add(f"{project}/director/{shot['id']}/clip.mp4")
        assert launch["context"] == {"take": launch["id"], "segment": "launch", "predecessor": None, "transition": "cut"}
        assert follow["context"] == {"take": follow["id"], "segment": "follow", "predecessor": launch["id"], "transition": "continuation"}
        assert launch["previous"]["latent_path"] == f"{project}/director" and launch["previous"]["clip_index"] == 0
        assert follow["previous"]["latent_path"] == f"{project}/director/{launch['id']}/clip_00001.safetensors"
        # The file check names the project, and the take context was written only into the submitted copies.
        mine = [query for query in asked if query["take"][0] in files]
        assert mine and all(query["project"] == [project] and query["video"] == ["clip.mp4"] for query in mine)
        # Receipts of the earlier stock-saver renders are still checked at their original location.
        legacy = [query for query in asked if query["take"][0] not in files]
        assert legacy and all("project" not in query and query["video"] == ["clip_00001_.mp4"] for query in legacy)
        assert page.evaluate("id => window.directorProjectGraph[id].inputs", save) == output[save]["inputs"]
        receipts = page.evaluate("id => window.comfyAPI.app.app.graph.getNodeById(id).properties.directorRenders.takes", director_id)
        assert [(take["project"], take["saver"], take["video"]["subfolder"]) for take in receipts] == [
            (project, "ArisuSaveVideoSegment", f"{project}/director/{launch['id']}"),
            (project, "ArisuSaveVideoSegment", f"{project}/director/{follow['id']}"),
        ]
        # A removed latent ends the take's use as a predecessor, not its footage: a trusted reopen reports it.
        files[launch["id"]] = {"video": True}
        page.evaluate(
            """async () => {
            const app = window.comfyAPI.app.app;
            await app.loadGraphData(app.graph.serialize(), true, true, app.extensionManager.workflow.activeWorkflow);
        }"""
        )
        expect(first).to_contain_text("Latent removed")
        expect(second).to_contain_text("Rendered")
    finally:
        # The receipts outlive this fixture: later trusted reloads of the workflow check the same files on the host.
        server.director_takes.update(files)
        page.evaluate("window.restoreDirectorFixture(); delete window.directorProjectGraph;")
        page.unroute("**/api/prompt", submit)
        page.unroute("**/api/history/*", check_history)
        page.unroute("**/api/arisu/resources/director-take?*", check_file)
        page.unroute("**/view?*filename=clip.mp4*")
