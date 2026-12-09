"""Exercise image preview resizing on the classic canvas and in Nodes 2.0."""

from __future__ import annotations

import json

import pytest
from playwright.sync_api import Locator, Page, expect

from tests.browser.support.harness import ROOT, add_node, resize_canvas_node, screenshot


def inspect_load_image_resize(page: Page, node_id: str, name: str):
    """A selected image fits a compact node below its initial preview height."""
    page.evaluate(
        """id => {
            const node = window.comfyAPI.app.app.graph.getNodeById(id);
            node.widgets.find(w => w.name === 'Browse').callback();
        }""",
        node_id,
    )
    page.locator("dialog[open] .arisu-browser-file").filter(has_text="scene.png").click()
    page.wait_for_function(
        """id => {
            const node = window.comfyAPI.app.app.graph.getNodeById(id);
            return node.imgs?.[0]?.naturalWidth > 0 && node.size[1] > 200;
        }""",
        arg=node_id,
    )
    resize_canvas_node(page, node_id, None, 180)
    compact = """id => {
            const node = window.comfyAPI.app.app.graph.getNodeById(id);
            return Math.abs(node.size[1] - 180) <= 2 && node.imgs?.[0]?.naturalWidth > 0;
        }"""
    page.wait_for_function(compact, arg=node_id)
    # Reopening the active workflow restores both the file and the compact preview.
    page.evaluate(
        """async () => {
            const app = window.comfyAPI.app.app, saved = JSON.parse(JSON.stringify(app.graph.serialize()));
            await app.loadGraphData(saved, true, false, app.extensionManager.workflow.activeWorkflow);
        }"""
    )
    page.wait_for_function(compact, arg=node_id)
    screenshot(page, name, "ArisuLoadImage-compact")
    resize_canvas_node(page, node_id, 420, 400)
    assert page.evaluate("id => Array.from(window.comfyAPI.app.app.graph.getNodeById(id).size)", node_id) == [420, 400]
    screenshot(page, name, "ArisuLoadImage-expanded")


def inspect_image_preview_resize(page: Page, name: str):
    """Resize a populated node in each renderer and measure the displayed image."""
    node_types = ("ArisuPreviewSaveImage", "ArisuPreviewSaveImageUpscale", "ArisuResizeImage")

    def populate(node_type: str) -> str:
        node_id = add_node(page, node_type)
        page.evaluate(
            """id => {
                const app = window.comfyAPI.app.app, node = app.graph.getNodeById(id);
                node.setSize([520, 380]);
                app.nodeOutputs[id] = { images: [{ filename: 'scene.png', type: 'temp', subfolder: '' }] };
                node.setDirtyCanvas(true, true);
            }""",
            node_id,
        )
        return node_id

    # On the classic canvas the preview is painted directly. Measure the vertical
    # span of the fixture's blue background at the horizontal center of the node.
    def painted_height(node_id: str) -> int:
        return page.evaluate(
            """async id => {
                await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                const app = window.comfyAPI.app.app, node = app.graph.getNodeById(id);
                const canvas = app.canvas.canvas, rect = canvas.getBoundingClientRect(), ds = app.canvas.ds;
                const x = (node.pos[0] + node.size[0] / 2 + ds.offset[0]) * ds.scale * canvas.width / rect.width;
                const { data } = canvas.getContext('2d').getImageData(x, 0, 1, canvas.height);
                const rows = [];
                for (let y = 0; y < canvas.height; y++) {
                    const i = y * 4;
                    if (data[i] === 0x30 && data[i + 1] === 0x57 && data[i + 2] === 0x6b) rows.push(y);
                }
                return rows.length ? rows.at(-1) - rows[0] + 1 : 0;
            }""",
            node_id,
        )

    for node_type in node_types:
        node_id = populate(node_type)
        page.wait_for_function("id => window.comfyAPI.app.app.graph.getNodeById(id).imgs?.[0]?.naturalWidth > 0", arg=node_id)
        resize_canvas_node(page, node_id, 520, 190)
        compact = painted_height(node_id)
        assert 0 < compact < 160
        resize_canvas_node(page, node_id, 640, 440)
        assert painted_height(node_id) - compact == pytest.approx(250, abs=3)
        screenshot(page, name, node_type + "-resized-classic")

    # The bundled workflows carry linked save paths and manually sized previews.
    # Load the whole graph and send a result to its existing node. Model nodes can
    # stay as placeholders on the isolated host because no prompt is queued.
    bundle = "Anima Arisu" if page.viewport_size["width"] == 1440 else "Qwen Image 2.1 Arisu (Edit)"
    workflow = json.loads((ROOT / "example_workflows" / (bundle + ".json")).read_text())
    saved = next(node for node in workflow["nodes"] if node["type"] == "ArisuPreviewSaveImageUpscale")
    node_id = str(saved["id"])
    size, links = page.evaluate(
        """async ([workflow, id]) => {
            const app = window.comfyAPI.app.app;
            await app.loadGraphData(workflow, true, true, null, {deferWarnings: true, skipAssetScans: true});
            const node = app.graph.getNodeById(id);
            app.canvas.ds.scale = 0.5;
            app.canvas.ds.offset = [240 - node.pos[0], 190 - node.pos[1]];
            app.nodeOutputs[id] = {images: [{filename: 'scene.png', type: 'temp', subfolder: ''}],
                animated: [false], path: ['ComfyUI'], upscale_model: ['none']};
            app.canvas.setDirty(true, true);
            return [Array.from(node.size), node.inputs.map(input => input.link)];
        }""",
        [workflow, node_id],
    )
    assert size == saved["size"]
    assert links == [item["link"] for item in saved["inputs"]]
    page.wait_for_function("id => window.comfyAPI.app.app.graph.getNodeById(id).imgs?.[0]?.naturalHeight === 600", arg=node_id)
    resize_canvas_node(page, node_id, 1200, 1180)
    # An 800×600 image fits this width at 1200×900, or 450 screen pixels at 50% zoom.
    assert painted_height(node_id) == pytest.approx(450, abs=2)

    def drag_corner(node: Locator, dx: int, dy: int):
        corner = node.locator('[data-corner="SE"]').bounding_box()
        assert corner
        x, y = corner["x"] + corner["width"] / 2, corner["y"] + corner["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + dx, y + dy, steps=8)
        page.mouse.up()

    page.evaluate("() => window.comfyAPI.app.app.extensionManager.setting.set('Comfy.VueNodes.Enabled', true)")
    for node_type in node_types:
        node_id = populate(node_type)
        node = page.locator(f'[data-node-id="{node_id}"]')
        preview = node.get_by_test_id("main-image")
        expect(preview).to_be_visible()
        preview.evaluate("image => image.decode()")

        drag_corner(node, 0, -150)
        node_before = node.bounding_box()
        image_before = preview.bounding_box()
        assert node_before and image_before and node_before["height"] < 300
        drag_corner(node, 120, 275)
        node_after = node.bounding_box()
        image_after = preview.bounding_box()
        assert node_after and image_after
        growth = node_after["height"] - node_before["height"]
        assert growth > 260
        assert image_after["height"] - image_before["height"] == pytest.approx(growth, abs=2)
        screenshot(page, name, node_type + "-resized")
        if node_type.startswith("ArisuPreviewSaveImage"):
            with page.expect_response("**/arisu/save_image") as saved:
                node.get_by_role("button", name="Save", exact=True).click()
            assert saved.value.ok
    page.evaluate("() => window.comfyAPI.app.app.extensionManager.setting.set('Comfy.VueNodes.Enabled', false)")
