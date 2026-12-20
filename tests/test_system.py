"""Offline integration tests. All changes are restricted to a temporary copy."""

import io
import json
import os
from pathlib import Path
import tempfile
import shutil
import unittest
import zipfile
import time
import base64
import httpx
import numpy as np
from PIL import Image
from openpyxl import load_workbook
from fastapi.testclient import TestClient
import laspy

_TMP = tempfile.TemporaryDirectory()
os.environ["KARST_HOME"] = _TMP.name
os.environ["DASHSCOPE_API_KEY"] = ""
os.environ["KARST_LEGACY_OPEN"] = "1"
from app.store import DATA, ROOT, WORK, OUT, uid, connect, get
from app.server import api
from app.ingest import parse_map
from app.geometry import measure, points
from app.detect import qwen_tile, tiles, merge
from tools.convert_at import convert
from tools.evaluate import evaluate

MID = uid("DEMO", "2026-05-08")
URL = "/api/m/" + MID
POLY = [[-4, 0], [0, 0], [0, 2], [-4, 2]]


class Project(unittest.TestCase):
    def setUp(self):
        self.assertEqual(DATA.parent, Path(_TMP.name).resolve())
        for f in (DATA, WORK, OUT):
            if f.is_dir():
                shutil.rmtree(f)
        shutil.copytree(ROOT / "data" / "DEMO", DATA / "DEMO")
        self.client = TestClient(api).__enter__()
        self.data = self.client.get(URL).json()
        self.im = next(i for i in self.data["images"] if i["path"] == "images/01_A.jpg")
        self.after = next(i for i in self.data["images"] if i["batch"] == "2026-05-21")
        with connect() as db:
            self.m = get(db, "missions", MID)

    def tearDown(self):
        self.client.__exit__(None, None, None)

    def test_demo_safe_import(self):
        self.assertEqual(len(self.data["issues"]), 2)
        self.assertEqual(len(self.data["images"]), 4)
        self.assertEqual(len(self.data["mission"]["assets"]["layers"]), 2)
        self.assertEqual(self.client.post("/api/scan", json={}).status_code, 200)
        self.assertEqual(self.client.get(URL).json()["issues"], self.data["issues"])

    def test_upload_and_duplicate(self):
        req = dict(pit="TK-09", title="本地试验", batch="2026-09-20")
        mid = self.client.post("/api/new", json=req).json()["id"]
        url = "/api/m/" + mid
        raw = (DATA / "DEMO" / "2026-05-08" / "images" / "01_A.jpg").read_bytes()
        for fn in ("原图.jpg", "再传.jpg", "原图.jpg"):
            r = self.client.post(url + "/upload", files={"files": (fn, raw, "image/jpeg")})
            self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.client.get(url).json()["images"]), 1)
        self.assertEqual(
            self.client.post("/api/new", json={**req, "pit": "../bad"}).status_code, 400
        )
        self.assertEqual(
            self.client.post("/api/scan", headers={"origin": "https://other.example"}).status_code,
            403,
        )

    def test_category_styles_and_legacy_labels(self):
        from app.palette import CATEGORIES, swatch

        self.assertEqual(self.data["categories"], list(CATEGORIES))
        self.assertEqual(len(set(CATEGORIES.values())), 7)
        for name, color in CATEGORIES.items():
            self.assertEqual(self.data["swatches"][name]["color"], color)
            self.assertEqual(swatch(name), swatch(" " + name + " "))
        self.assertEqual(swatch("疑似建筑碎料"), swatch("建筑碎料"))
        self.assertEqual(swatch("包装混合堆"), swatch("袋装混合堆"))
        self.assertEqual(swatch("废纸箱"), swatch("废 纸箱"))
        self.assertNotEqual(swatch("废纸箱"), swatch("废电池"))
        self.assertNotIn(swatch("高饱和色斑")["color"], CATEGORIES.values())

    def test_qwen_multiclass_marked_image(self):
        """模拟千问同图七类，经过坐标转换、数据库、图片路由后核对真实像素。"""
        from app import detect, report
        from app.palette import CATEGORIES

        names = list(CATEGORIES)
        rects = [
            [0, 0, 160, 150],
            [335, 6, 500, 180],
            [755, 69, 932, 174],
            [20, 412, 201, 557],
            [764, 392, 913, 505],
            [59, 738, 228, 905],
            [790, 860, 999, 999],
        ]

        def handler(req):
            prompt = json.loads(req.content)["messages"][0]["content"][1]["text"]
            self.assertTrue(all(name in prompt for name in names))
            payload = {
                "readable": True,
                "objects": [dict(label=k, bbox_2d=xy) for k, xy in zip(names, rects)],
            }
            return httpx.Response(
                200, json={"choices": [{"message": {"content": json.dumps(payload)}}]}
            )

        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            response = qwen_tile(Image.new("RGB", (960, 720)), (0, 0), c)
        with connect(True) as db:
            for obj in response["objects"]:
                detect.add_box(db, self.im["id"], obj, "千问接口测试")
        data = self.client.get(URL).json()
        rendered = report.annotated(self.im, data["boxes"])
        jpeg = self.client.get("/api/img/" + self.im["id"] + "?size=0&mark=true")
        self.assertEqual(jpeg.status_code, 200)
        downloaded = Image.open(io.BytesIO(jpeg.content))
        for b in data["boxes"]:
            if b["source"] != "千问接口测试":
                continue
            x, y, _, bottom = b["bbox"]
            spot = (x + 1, (y + bottom) // 2)
            color = data["swatches"][b["label"]]["color"]
            expected = tuple(bytes.fromhex(color[1:]))
            self.assertEqual(rendered.getpixel(spot), expected)
            self.assertTrue(np.allclose(downloaded.getpixel(spot), expected, atol=14))
        self.assertTrue(self.client.get(URL + "/export/pdf").content.startswith(b"%PDF"))

    def test_confirm_relabel_exclude(self):
        from app.report import annotated
        from app.palette import CATEGORIES

        url = "/api/img/" + self.im["id"]
        edit = dict(actor="甲", label="塑料包装", action="待查", bbox=[18, 55, 202, 160])
        before = annotated(self.im, self.data["boxes"])
        res = self.client.post(url + "/box", json=edit).json()
        bid = res["box"]
        iid = None
        for action, name in [
            ("待查", "塑料包装"),
            ("确认", "塑料包装"),
            ("确认", "金属废物"),
            ("排除", "金属废物"),
        ]:
            upd = dict(edit, action=action, label=name, link=iid if action == "确认" else None)
            r = self.client.post("/api/box/" + str(bid), json=upd)
            self.assertEqual(r.status_code, 200, r.text)
            iid = r.json()["issue"]
            data = self.client.get(URL).json()
            b = next(t for t in data["boxes"] if t["id"] == bid)
            self.assertEqual(b["original"]["label"], "塑料包装")
            pic = annotated(self.im, data["boxes"])
            if action == "排除":
                self.assertEqual(pic.tobytes(), before.tobytes())
            else:
                self.assertEqual(pic.getpixel((19, 98)), tuple(bytes.fromhex(CATEGORIES[name][1:])))

    def test_qwen_auth(self):
        r = self.client.post(
            URL + "/detect", json=dict(images=[self.im["id"]], mode="qwen", allow=False)
        )
        self.assertEqual(r.status_code, 400)

    def test_tiled_qwen_contract_no_network(self):
        seen = []

        def handler(req):
            data = json.loads(req.content)
            uri = data["messages"][0]["content"][0]["image_url"]["url"]
            with Image.open(io.BytesIO(base64.b64decode(uri.split(",")[1]))) as im:
                self.assertFalse(im.getexif())
                seen.append(im.size)
            content = {
                "readable": True,
                "objects": [{"label": "包装", "bbox_2d": [0, 0, 999, 999], "evidence": "可见包装"}],
            }
            return httpx.Response(
                200, json={"choices": [{"message": {"content": json.dumps(content)}}]}
            )

        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            ret = qwen_tile(Image.new("RGB", (400, 300)), (40, 50), c)
        self.assertEqual(seen, [(400, 300)])
        self.assertEqual(ret["objects"][0]["bbox"], [40, 50, 440, 350])
        self.assertEqual(len(merge(ret["objects"] * 2)), 1)
        self.assertEqual(tiles(1999, 1999)[-1][-2:], (1999, 1999))

    def test_color_job_dedup(self):
        for i in range(2):
            job = self.client.post(
                URL + "/detect", json={"images": [self.im["id"]], "mode": "color"}
            ).json()
            for _ in range(200):
                state = self.client.get("/api/job/" + job["id"]).json()
                if state["state"] == "完成":
                    break
                time.sleep(0.025)
            self.assertEqual(state["state"], "完成")
            data = self.client.get(URL).json()
            if i == 0:
                n = len(data["boxes"])
                self.assertGreater(n, 3)
            else:
                self.assertEqual(len(data["boxes"]), n)
        image = next(i for i in data["images"] if i["id"] == self.im["id"])
        truth = {image["batch"] + "/" + image["path"]: image["last_run"]["objects"]}
        self.assertEqual(evaluate(data, truth, "本地色斑筛查")["F1"], 1)

    def test_known_volume_and_single_epoch(self):
        for base in ("geometry/base.csv", ""):
            r = measure(self.m, "geometry/surface.csv", base, POLY, 0.10, 0.05)
            self.assertAlmostEqual(r["volume"], 2.4, 4)
            self.assertAlmostEqual(r["area"], 8)
            self.assertEqual(r["range"], [2.0, 2.8])
            self.assertEqual(r["coverage"], 1)

    def test_refusal(self):
        badpoly = [[0, 0], [0, 3], [5, 1], [2, 5]]
        with self.assertRaises(ValueError):
            measure(self.m, "geometry/surface.csv", "geometry/base.csv", badpoly, 0.1, 0.05)
        r = measure(
            self.m,
            "geometry/surface.csv",
            "geometry/base.csv",
            [[2, 2], [3, 2], [3, 4], [2, 4]],
            0.1,
            0.05,
        )
        self.assertIsNone(r["volume"])
        self.assertEqual(
            self.client.post(
                "/api/issue/1/measure",
                json=dict(
                    actor="A",
                    surface="geometry/surface.csv",
                    base="",
                    polygon=POLY,
                    step=0.1,
                    noise=0.05,
                ),
            ).status_code,
            400,
        )

    def test_camera_projection(self):
        r = self.client.get("/api/box/1/project", params={"model": "models/pit.obj"}).json()
        self.assertTrue(np.allclose(r["xyz"], [-2, 1, 0.31], atol=0.04))
        self.assertEqual(len(r["hits"]), 5)
        self.assertEqual(
            self.client.get("/api/box/2/project", params={"model": "models/pit.obj"}).status_code,
            400,
        )

    def test_kmz_las_and_xml(self):
        root = DATA / "DEMO" / "2026-05-08"
        with zipfile.ZipFile(root / "kml" / "packed.kmz", "w") as z:
            z.write(root / "kml" / "boundary.kml", "doc.kml")
        self.assertEqual(parse_map(root / "kml" / "packed.kmz")[0]["kind"], "Polygon")
        pc = laspy.create()
        pc.x = [0, 1, 2]
        pc.y = [1, 2, 3]
        pc.z = [0, 1, 3]
        pc.write(root / "geometry" / "points.las")
        self.client.post("/api/scan")
        with connect() as db:
            m = get(db, "missions", MID)
        self.assertEqual(points(m, "geometry/points.las").shape, (3, 3))
        mat = "".join(f"<M_{i}{j}>{int(i == j)}</M_{i}{j}>" for i in range(3) for j in range(3))
        (root / "AT" / "cameras.json").unlink()
        (root / "AT" / "BlocksExchange.xml").write_text(
            "<BlocksExchange><Photogroup><ImageDimensions><Width>960</Width><Height>720</Height></ImageDimensions><FocalLengthPixels>900</FocalLengthPixels><Photo><ImagePath>01_A.jpg</ImagePath><Pose><Rotation>"
            + mat
            + "</Rotation><Center><x>5</x><y>8</y><z>9</z></Center></Pose></Photo></Photogroup></BlocksExchange>"
        )
        convert(root, "models/pit.obj", [2, 3, 4])
        params = json.loads((root / "AT" / "cameras.json").read_text())["images/01_A.jpg"]
        self.assertEqual(params["C"], [3, 5, 5])

    def test_create_box_and_bind(self):
        self.assertEqual(
            self.client.post(
                "/api/box/2", json=dict(actor="A", label="包装混合堆", action="确认", link=1)
            ).status_code,
            200,
        )
        self.assertEqual(len(self.client.get(URL).json()["issues"]), 2)
        url = "/api/img/" + self.im["id"] + "/box"
        r = self.client.post(
            url, json=dict(actor="A", label="其他", action="确认", bbox=[2, 4, 16, 55])
        )
        self.assertEqual(r.json()["issue"], 3)
        self.assertEqual(
            self.client.post(
                url, json=dict(actor="A", label="其他", bbox=[2, 4, 6160, 55])
            ).status_code,
            400,
        )

    def test_closure_requires_later_evidence(self):
        def send(op, **kwargs):
            return self.client.post(
                "/api/issue/1/state", json=dict(op=op, actor="测试甲", note="记录", **kwargs)
            ).status_code

        self.assertEqual(send("通过"), 400)
        self.assertEqual(send("派单", owner="测试队", due="2026-05-10"), 200)
        self.assertEqual(send("提交处置"), 200)
        self.assertEqual(send("补拍"), 200)
        self.assertEqual(send("通过", visible=True, image=self.im["id"]), 400)
        self.assertEqual(send("通过", visible=True, image=self.after["id"]), 400)
        self.assertEqual(send("补交影像", image=self.after["id"]), 200)
        self.assertEqual(send("通过", visible=False, image=self.after["id"]), 400)
        self.assertEqual(send("通过", visible=True, image=self.after["id"]), 200)
        self.assertEqual(send("派单", owner="测试队", due="2026-05-10"), 400)

    def test_default_cloud_requires_consent(self):
        from unittest.mock import patch
        from app import detect

        self.assertEqual(self.client.get("/api").json()["default_mode"], "qwen")
        with patch.object(detect, "KEY", "local-test"), patch.object(detect.POOL, "submit") as pool:
            self.assertEqual(
                self.client.post(URL + "/detect", json={"images": [self.im["id"]]}).status_code, 400
            )
            pool.assert_not_called()
            r = self.client.post(URL + "/detect", json={"images": [self.im["id"]], "allow": True})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(pool.call_args.args[3], "qwen")

    def test_yolo_label_zip(self):
        from app.yolo_labels import format_row

        self.assertEqual(
            format_row(2, [0, 0, 200, 100], 400, 200),
            "2 0.250000000 0.250000000 0.500000000 0.500000000",
        )
        url = "/api/img/" + self.im["id"] + "/box"
        for action, label in (("排除", "误报"), ("待查", "轮胎")):
            self.client.post(
                url, json=dict(label=label, bbox=[1, 2, 91, 82], actor="甲", action=action)
            )
        with zipfile.ZipFile(io.BytesIO(self.client.get(URL + "/yolo.zip").content)) as z:
            categories = z.read("classes.txt").decode().splitlines()
            self.assertEqual(categories[:7], self.data["categories"])
            self.assertEqual(categories[7:], ["轮胎"])
            manifest = json.loads(z.read("manifest.json"))
            self.assertEqual(len(manifest["images"]), 3)
            image = next(im for im in manifest["images"] if im["path"] == self.im["path"])
            self.assertEqual(image["records"][-1]["source"], "人工标注")
            self.assertEqual(image["records"][-1]["state"], "待复核")
            self.assertEqual(len(z.read(image["label_file"]).splitlines()), 2)
            self.assertEqual(z.read(image["label_file"]).splitlines()[0].split()[0], b"1")
            self.assertEqual(z.read(image["label_file"]).splitlines()[1].split()[0], b"7")

    def issue_step(self, op, expected=200, **kwargs):
        info = {"actor": "巡护员", "op": op, **kwargs}
        r = self.client.post("/api/issue/1/state", json=info)
        self.assertEqual(r.status_code, expected, r.text)
        return self.client.get(URL).json()["issues"][0]

    def test_stage_and_return(self):
        issue = self.data["issues"][0]
        self.assertEqual(issue["stage"], "待派单")
        self.assertNotIn("提交处置", issue["actions"])
        self.issue_step("提交处置", 400, note="不能跳步")
        self.issue_step("派单", 400, owner="甲", due="2026-02-30")
        self.issue_step("派单", 400, owner="甲", due="2026-05-01")
        out = self.issue_step("派单", owner="乙", due="2026-06-01", revision=issue["revision"])
        self.assertEqual(out["stage"], "待处置")
        self.issue_step("派单", 400, owner="乙", due="2026-06-01")
        self.issue_step("提交处置", 400, revision=issue["revision"], note="过期窗口")
        self.assertEqual(self.issue_step("提交处置", note="清理记录001")["stage"], "待复查")
        self.issue_step("退回", 400)
        out = self.issue_step("退回", note="坑壁有残余")
        self.assertEqual(out["stage"], "待整改")
        self.assertEqual(out["instruction"], "坑壁有残余")
        out = self.issue_step("改派", owner="丙", due="2026-06-02")
        self.assertEqual((out["stage"], out["owner"]), ("待整改", "丙"))
        self.assertEqual(self.issue_step("提交处置", note="已补清")["stage"], "待复查")

    def test_retake_proof_and_readonly(self):
        self.issue_step("派单", owner="测试", due="2026-06-01")
        self.issue_step("提交处置", note="完成")
        out = self.issue_step("补拍", note="请补拍坑底", image=self.after["id"])
        self.assertEqual(out["stage"], "待补拍")
        self.issue_step("补交影像", 400, image=self.after["id"])
        route = "/api/issue/1/evidence"

        def upload(batch, blob):
            return self.client.post(
                route, params={"batch": batch}, files={"file": ("复查.jpg", blob, "image/jpeg")}
            )

        before = (DATA / "DEMO" / "2026-05-08" / self.im["path"]).read_bytes()
        self.assertEqual(upload("2026-05-22", before).status_code, 400)
        self.assertEqual(upload("2026-05-22", b"no photo").status_code, 400)
        buf = io.BytesIO()
        Image.new("RGB", (320, 240), "grey").save(buf, format="JPEG")
        self.assertEqual(upload("2026-05-08", buf.getvalue()).status_code, 400)
        r = upload("2026-05-22", buf.getvalue())
        self.assertEqual(r.status_code, 200, r.text)
        key = r.json()["image"]
        self.assertEqual(upload("2026-05-22", buf.getvalue()).json()["image"], key)
        self.issue_step("通过", 400, image=key, note="不能跳过补交", visible=True)
        out = self.issue_step("补交影像", image=key)
        self.assertEqual(out["stage"], "待复查")
        out = self.issue_step("通过", image=key, note="确认", visible=True)
        self.assertEqual(out["stage"], "已销号")
        self.assertFalse(out["actions"])
        self.assertEqual(upload("2026-05-23", buf.getvalue()).status_code, 400)
        self.issue_step("更名", 400, label="禁止变更")

    def test_altered_and_unrelated_proof(self):
        self.issue_step("派单", owner="测试", due="2026-06-01")
        self.issue_step("提交处置", note="完成")
        target = DATA / "DEMO" / "2026-05-21" / self.after["path"]
        req = {"pit": "TK-02", "title": "外坑", "batch": "2026-05-23"}
        mid = self.client.post("/api/new", json=req).json()["id"]
        self.client.post(
            "/api/m/" + mid + "/upload", files={"files": ("外坑.jpg", target.read_bytes())}
        )
        other = self.client.get("/api/m/" + mid).json()["images"][0]
        self.issue_step("通过", 400, visible=True, note="跨坑", image=other["id"])
        target.write_bytes(b"modified")
        out = self.issue_step(
            "通过", 400, visible=True, note="影像已被替换", image=self.after["id"]
        )
        self.assertEqual(out["stage"], "待复查")

    def test_original_thumbnail_and_annotation(self):
        url = "/api/img/" + self.im["id"]
        for qs in ("?size=180", "?size=180", "?size=0", "?size=0&mark=true"):
            r = self.client.get(url + qs)
            self.assertEqual(r.status_code, 200)
            image = Image.open(io.BytesIO(r.content))
            self.assertEqual(image.size, (200, 150) if "180" in qs else (960, 720))
        self.assertTrue((WORK / (self.im["id"] + "-thumb.jpg")).exists())

    def test_downloads(self):
        for ext in ["xlsx", "pdf", "json"]:
            r = self.client.get(URL + "/export/" + ext)
            self.assertEqual(r.status_code, 200)
            if ext == "xlsx":
                book = load_workbook(io.BytesIO(r.content))
                self.assertEqual(book["问题清单"]["H2"].value, 8)
                self.assertEqual(book["问题清单"]["I2"].value, 2.4)
            elif ext == "pdf":
                self.assertTrue(r.content.startswith(b"%PDF"))
            else:
                self.assertEqual(r.json()["pit"]["id"], "DEMO")


class CollabProject(unittest.TestCase):
    """双角色协同、工单状态机、证据快照与并发控制的离线集成测试。"""

    def setUp(self):
        self.assertEqual(DATA.parent, Path(_TMP.name).resolve())
        for f in (DATA, WORK, OUT):
            if f.is_dir():
                shutil.rmtree(f)
        shutil.copytree(ROOT / "data" / "DEMO", DATA / "DEMO")
        self.client = TestClient(api).__enter__()
        self.admin_token, self.admin_user = self.login("admin", "admin123")
        self.admin2_token, self.admin2_user = self.login("admin2", "admin123")
        self.pilot_token, self.pilot_user = self.login("pilot", "pilot123")
        self.client.cookies.clear()

    def tearDown(self):
        self.client.cookies.clear()
        self.client.__exit__(None, None, None)

    # ---- helpers ---------------------------------------------------------

    def login(self, username, password):
        r = self.client.post("/api/auth/login", json={"username": username, "password": password})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        return body["token"], body["user"]

    @staticmethod
    def auth(token):
        return {"Authorization": f"Bearer {token}"}

    @staticmethod
    def key(prefix="k"):
        return f"{prefix}-{time.time_ns()}"

    def overview(self, token):
        r = self.client.get("/api/collab/overview", headers=self.auth(token))
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def detail(self, token, oid, expect=200):
        r = self.client.get(f"/api/collab/orders/{oid}", headers=self.auth(token))
        self.assertEqual(r.status_code, expect, r.text)
        return r.json()

    def act(self, token, oid, action, version, payload=None, key=None, expect=200):
        key = key or self.key(action)
        r = self.client.post(
            f"/api/collab/orders/{oid}/actions",
            headers=self.auth(token),
            json={
                "action": action,
                "expected_version": version,
                "idempotency_key": key,
                "payload": payload or {},
            },
        )
        self.assertEqual(r.status_code, expect, f"{action}: {r.text}")
        return r.json()

    @staticmethod
    def photo(color=(30, 120, 200), size=(640, 480)):
        buf = io.BytesIO()
        Image.new("RGB", size, color).save(buf, format="JPEG", quality=88)
        return buf.getvalue()

    def upload(self, token, oid, data, name="after.jpg", client_uuid="", expect=200):
        r = self.client.post(
            f"/api/collab/orders/{oid}/evidence",
            headers=self.auth(token),
            files={"file": (name, data, "image/jpeg")},
            data={"client_uuid": client_uuid, "captured_at": "2026-12-18T10:00:00+08:00"},
        )
        self.assertEqual(r.status_code, expect, r.text)
        return r.json()

    def confirm_candidate(self, expect=200):
        ov = self.overview(self.admin_token)
        self.assertTrue(ov["candidates"], "应存在待复核 AI 候选点")
        box_id = ov["candidates"][0]["box_id"]
        key = self.key("cand")
        r = self.client.post(
            f"/api/collab/candidates/{box_id}/confirm",
            headers=self.auth(self.admin_token),
            json={"idempotency_key": key},
        )
        self.assertEqual(r.status_code, expect, r.text)
        return r.json(), box_id, key

    def new_order(self):
        body, _box, _key = self.confirm_candidate()
        return body["order"]

    def to_pending_review(self, color=(30, 120, 200)):
        """从新建工单走到待复核，返回 (detail, 已提交证据, 上传的字节)。"""
        order = self.new_order()
        oid = order["id"]
        d = self.act(self.admin_token, oid, "ASSIGN", order["version"], {"pilot_id": self.pilot_user["id"]})
        d = self.act(self.pilot_token, oid, "ACCEPT", d["version"])
        raw = self.photo(color)
        ev = self.upload(self.pilot_token, oid, raw, client_uuid=self.key("ev"))
        d = self.act(
            self.pilot_token,
            oid,
            "SUBMIT",
            d["version"],
            {"evidence_ids": [ev["id"]], "note": "已清理并装袋清运"},
        )
        return d, ev, raw

    # ---- tests -----------------------------------------------------------

    def test_auth_roles_and_legacy_gate(self):
        anon = TestClient(api)
        self.assertEqual(anon.get("/api/collab/overview").status_code, 401)
        self.assertEqual(anon.get("/api/auth/me").status_code, 401)
        demo = anon.get("/api/auth/demo-accounts")
        self.assertEqual(demo.status_code, 200)
        self.assertEqual(len(demo.json()["accounts"]), 3)
        self.assertTrue(all(a["password_hint"] for a in demo.json()["accounts"]))

        # 同一账号允许多设备同时在线，不互踢
        token_again, _ = self.login("admin", "admin123")
        self.assertEqual(self.client.get("/api/auth/me", headers=self.auth(self.admin_token)).status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers=self.auth(token_again)).status_code, 200)

        # 飞手只能看到指派给自己的工单
        pilot_ov = self.overview(self.pilot_token)
        self.assertEqual(pilot_ov["orders"], [])
        self.assertEqual(pilot_ov["pilots"], [])
        self.assertEqual(pilot_ov["candidates"], [])

        admin_ov = self.overview(self.admin_token)
        seeded = admin_ov["orders"][0]
        self.assertEqual(seeded["status"], "PENDING_DISPATCH")
        self.assertTrue(admin_ov["candidates"])
        self.assertEqual(len(admin_ov["pilots"]), 1)

        # 角色边界
        r = self.client.get(f"/api/collab/orders/{seeded['id']}", headers=self.auth(self.pilot_token))
        self.assertEqual(r.status_code, 403)
        cand = admin_ov["candidates"][0]
        r = self.client.post(
            f"/api/collab/candidates/{cand['box_id']}/confirm",
            headers=self.auth(self.pilot_token),
            json={"idempotency_key": self.key("pilot-confirm")},
        )
        self.assertEqual(r.status_code, 403)
        r = self.client.post(
            f"/api/collab/orders/{seeded['id']}/actions",
            headers=self.auth(self.pilot_token),
            json={
                "action": "ASSIGN",
                "expected_version": 1,
                "idempotency_key": self.key("pilot-assign"),
                "payload": {"pilot_id": self.pilot_user["id"]},
            },
        )
        self.assertIn(r.status_code, (403, 409))

        # 旧接口门禁：未登录 401，飞手只读、管理员可写
        old = os.environ.get("KARST_LEGACY_OPEN")
        os.environ["KARST_LEGACY_OPEN"] = "0"
        try:
            r = anon.get("/api")
            self.assertEqual(r.status_code, 401)
            self.assertEqual(r.json()["code"], "UNAUTHENTICATED")
            self.assertEqual(self.client.get("/api", headers=self.auth(self.pilot_token)).status_code, 200)
            self.assertEqual(
                self.client.post("/api/scan", headers=self.auth(self.pilot_token), json={}).status_code, 403
            )
            self.assertEqual(
                self.client.post("/api/scan", headers=self.auth(self.admin_token), json={}).status_code, 200
            )
        finally:
            os.environ["KARST_LEGACY_OPEN"] = old if old is not None else "1"

        # 页面与旧工作台入口（按生产默认门禁检查）
        os.environ["KARST_LEGACY_OPEN"] = "0"
        try:
            self.assertIn("collab.js", anon.get("/").text)
            self.assertIn("const $ =", anon.get("/static/collab.js").text)
            r = anon.get("/studio", follow_redirects=False)
            self.assertEqual(r.status_code, 302)
            r = self.client.get("/studio", headers={"Cookie": f"karst_session={self.admin_token}"}, follow_redirects=False)
            self.assertEqual(r.status_code, 200)
            self.assertIn("app.js", r.text)
        finally:
            os.environ["KARST_LEGACY_OPEN"] = old if old is not None else "1"

    def test_full_workflow_snapshot_and_duplicate_evidence(self):
        body, box_id, cand_key = self.confirm_candidate()
        order = body["order"]
        oid = order["id"]
        self.assertEqual(order["status"], "PENDING_DISPATCH")
        self.assertEqual(order["version"], 1)
        self.assertEqual(order["available_actions"], ["ASSIGN"])
        self.assertTrue(order["before"]["url"].startswith("/api/img/"))

        # 确认建单幂等 + 同一点不能重复建单
        r = self.client.post(
            f"/api/collab/candidates/{box_id}/confirm",
            headers=self.auth(self.admin_token),
            json={"idempotency_key": cand_key},
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["order"]["id"], oid)
        r = self.client.post(
            f"/api/collab/candidates/{box_id}/confirm",
            headers=self.auth(self.admin_token),
            json={"idempotency_key": self.key("cand-again")},
        )
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["code"], "ALREADY_HANDLED")

        # 确认前不能上传
        raw_a = self.photo((30, 120, 200))
        self.upload(self.pilot_token, oid, raw_a, expect=409)

        d = self.act(self.admin_token, oid, "ASSIGN", 1, {"pilot_id": self.pilot_user["id"]})
        self.assertEqual((d["status"], d["version"], d["assignee"]["id"]), ("ASSIGNED", 2, self.pilot_user["id"]))
        self.assertEqual(d["available_actions"], ["REASSIGN", "UNASSIGN"])
        pilot_view = self.detail(self.pilot_token, oid)
        self.assertEqual(pilot_view["available_actions"], ["ACCEPT", "DECLINE"])

        # 待接单不能上传
        self.upload(self.pilot_token, oid, raw_a, expect=409)

        # 旧版本接单 -> 409 并带最新详情；管理员不能替飞手接单
        stale = self.act(self.pilot_token, oid, "ACCEPT", 1, expect=409)
        self.assertEqual(stale["code"], "STALE_STATE")
        self.assertEqual(stale["current"]["version"], 2)
        self.assertEqual(stale["current"]["status"], "ASSIGNED")
        forbid = self.act(self.admin_token, oid, "ACCEPT", 2, expect=403)
        self.assertIn("仅飞手", forbid["detail"])

        # 幂等接单：同一 key 重放返回同一结果，版本只加一次
        accept_key = self.key("accept")
        d = self.act(self.pilot_token, oid, "ACCEPT", 2, key=accept_key)
        self.assertEqual((d["status"], d["version"]), ("IN_PROGRESS", 3))
        replay = self.act(self.pilot_token, oid, "ACCEPT", 2, key=accept_key)
        self.assertEqual((replay["status"], replay["version"]), ("IN_PROGRESS", 3))

        # 草稿上传：client_uuid 幂等 + 同图去重
        ev1 = self.upload(self.pilot_token, oid, raw_a, client_uuid="evt-first-0001")
        ev1_again = self.upload(self.pilot_token, oid, raw_a, client_uuid="evt-first-0001")
        self.assertEqual(ev1_again["id"], ev1["id"])
        ev1_dup = self.upload(self.pilot_token, oid, raw_a, client_uuid="evt-first-0002")
        self.assertEqual(ev1_dup["id"], ev1["id"])
        self.assertEqual(self.detail(self.admin_token, oid)["draft_count"], 1)

        # 删除草稿后可重新上传同一张（尚未提交过）
        r = self.client.delete(f"/api/collab/orders/{oid}/evidence/{ev1['id']}", headers=self.auth(self.pilot_token))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.detail(self.admin_token, oid)["draft_count"], 0)
        ev2 = self.upload(self.pilot_token, oid, raw_a, client_uuid="evt-first-0003")
        self.assertNotEqual(ev2["id"], ev1["id"])

        # 无证据不能提交
        r = self.client.post(
            f"/api/collab/orders/{oid}/actions",
            headers=self.auth(self.pilot_token),
            json={
                "action": "SUBMIT",
                "expected_version": 3,
                "idempotency_key": self.key("submit-empty"),
                "payload": {"evidence_ids": []},
            },
        )
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["code"], "EVIDENCE_REQUIRED")

        # 提交即快照
        d = self.act(self.pilot_token, oid, "SUBMIT", 3, {"evidence_ids": [ev2["id"]], "note": "已清理"})
        self.assertEqual((d["status"], d["version"]), ("PENDING_REVIEW", 4))
        self.assertEqual(len(d["submissions"]), 1)
        self.assertEqual(d["submissions"][0]["status"], "PENDING_REVIEW")
        self.assertEqual([e["id"] for e in d["submissions"][0]["evidence"]], [ev2["id"]])
        self.assertEqual(d["draft_count"], 0)
        self.assertEqual(self.detail(self.pilot_token, oid)["available_actions"], ["WITHDRAW"])
        self.assertEqual(self.detail(self.admin_token, oid)["available_actions"], ["APPROVE_CLOSE", "REJECT"])

        # 退回必须填原因
        r = self.client.post(
            f"/api/collab/orders/{oid}/actions",
            headers=self.auth(self.admin_token),
            json={
                "action": "REJECT",
                "expected_version": 4,
                "idempotency_key": self.key("reject-empty"),
                "payload": {"comment": ""},
            },
        )
        self.assertEqual(r.status_code, 400)

        d = self.act(self.admin_token, oid, "REJECT", 4, {"comment": "右下角仍有编织袋残留，请重新拍摄"})
        self.assertEqual((d["status"], d["version"]), ("REJECTED", 5))
        self.assertEqual(d["latest_submission"]["status"], "REJECTED")
        pv = self.detail(self.pilot_token, oid)
        self.assertEqual(pv["submissions"][0]["review_comment"], "右下角仍有编织袋残留，请重新拍摄")
        self.assertEqual(pv["draft_evidence"], [])

        # 已提交过的照片不能再次使用（上传与提交两道校验）
        dup = self.upload(self.pilot_token, oid, raw_a, client_uuid="evt-first-0004", expect=400)
        self.assertEqual(dup["code"], "DUPLICATE_EVIDENCE")

        raw_b = self.photo((200, 80, 40))
        ev_b = self.upload(self.pilot_token, oid, raw_b, name="retake.jpg", client_uuid="evt-second-0001")
        d = self.act(self.pilot_token, oid, "SUBMIT", 5, {"evidence_ids": [ev_b["id"]], "note": "已重新清理"})
        self.assertEqual((d["status"], d["version"]), ("PENDING_REVIEW", 6))
        self.assertEqual(len(d["submissions"]), 2)
        self.assertEqual(d["submissions"][1]["attempt_no"], 2)
        self.assertEqual(len(d["submissions"][0]["evidence"]), 1)  # 历史快照不被后续提交覆盖

        # 销号必须确认清理完成
        r = self.client.post(
            f"/api/collab/orders/{oid}/actions",
            headers=self.auth(self.admin_token),
            json={
                "action": "APPROVE_CLOSE",
                "expected_version": 6,
                "idempotency_key": self.key("approve-unchecked"),
                "payload": {"comment": "ok"},
            },
        )
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["code"], "CONFIRM_REQUIRED")

        d = self.act(
            self.admin_token,
            oid,
            "APPROVE_CLOSE",
            6,
            {"confirmed_clean": True, "comment": "前后对比清晰，同意销号"},
        )
        self.assertEqual((d["status"], d["version"]), ("CLOSED", 7))
        self.assertEqual(d["closed_by"]["id"], self.admin_user["id"])
        self.assertEqual(d["submissions"][1]["status"], "APPROVED")
        self.assertEqual(self.detail(self.pilot_token, oid)["available_actions"], [])

        # 管理员可查看已提交证据文件，草稿才受限
        r = self.client.get(ev_b["url"], headers=self.auth(self.admin_token))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-type"].split(";")[0], "image/jpeg")
        self.assertEqual(r.content, raw_b)

        # 已销号不能继续上传
        self.upload(self.pilot_token, oid, self.photo((10, 10, 10)), expect=409)

        # 异常重开：回到待派单、撤销指派、保留全部历史；旧照片仍不能复用
        d = self.act(self.admin_token, oid, "REOPEN", 7, {"reason": "复核发现同点位还有一处堆积"})
        self.assertEqual((d["status"], d["version"]), ("PENDING_DISPATCH", 8))
        self.assertIsNone(d["assignee"])
        self.assertIsNone(d["closed_at"])
        self.assertEqual(len(d["submissions"]), 2)
        self.assertEqual(self.detail(self.pilot_token, oid, expect=403)["code"], "FORBIDDEN")

        d = self.act(self.admin_token, oid, "ASSIGN", 8, {"pilot_id": self.pilot_user["id"]})
        d = self.act(self.pilot_token, oid, "ACCEPT", d["version"])
        dup = self.upload(self.pilot_token, oid, raw_b, client_uuid="evt-reuse-0001", expect=400)
        self.assertEqual(dup["code"], "DUPLICATE_EVIDENCE")

    def test_concurrent_approval_and_withdraw_race(self):
        from concurrent.futures import ThreadPoolExecutor

        d, _ev, _raw = self.to_pending_review()
        oid = d["id"]
        version = d["version"]

        def approve(token, key):
            client = TestClient(api)
            r = client.post(
                f"/api/collab/orders/{oid}/actions",
                headers=self.auth(token),
                json={
                    "action": "APPROVE_CLOSE",
                    "expected_version": version,
                    "idempotency_key": key,
                    "payload": {"confirmed_clean": True, "comment": "并发审批测试"},
                },
            )
            return key, token, r.status_code, r.json()

        jobs = [(self.admin_token, self.key("race-a")), (self.admin2_token, self.key("race-b"))]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda job: approve(*job), jobs))

        codes = sorted(item[2] for item in results)
        self.assertEqual(codes, [200, 409], results)
        winner = next(item for item in results if item[2] == 200)
        loser = next(item for item in results if item[2] == 409)
        self.assertEqual(winner[3]["status"], "CLOSED")
        self.assertEqual(loser[3]["code"], "STALE_STATE")
        self.assertEqual(loser[3]["current"]["status"], "CLOSED")

        final = self.detail(self.admin_token, oid)
        self.assertEqual(final["version"], version + 1)
        approve_events = [e for e in final["events"] if e["event_type"] == "APPROVE_CLOSE"]
        self.assertEqual(len(approve_events), 1)

        # 胜者的同 key 重放命中缓存，不因 expected_version 过期而报错，也不重复记账
        r = self.client.post(
            f"/api/collab/orders/{oid}/actions",
            headers=self.auth(winner[1]),
            json={
                "action": "APPROVE_CLOSE",
                "expected_version": version,
                "idempotency_key": winner[0],
                "payload": {"confirmed_clean": True, "comment": "并发审批测试"},
            },
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["version"], version + 1)
        self.assertEqual(len([e for e in r.json()["events"] if e["event_type"] == "APPROVE_CLOSE"]), 1)

        # 飞手撤回与管理员审批竞争：旧版本撤回被拒绝，不覆盖已销号状态
        r = self.client.post(
            f"/api/collab/orders/{oid}/actions",
            headers=self.auth(self.pilot_token),
            json={
                "action": "WITHDRAW",
                "expected_version": version,
                "idempotency_key": self.key("withdraw-race"),
                "payload": {"reason": "照片传错了"},
            },
        )
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["code"], "STALE_STATE")
        self.assertEqual(r.json()["current"]["status"], "CLOSED")
        final = self.detail(self.admin_token, oid)
        self.assertEqual(final["status"], "CLOSED")
        self.assertFalse([e for e in final["events"] if e["event_type"] == "WITHDRAW"])

    def test_reassign_draft_isolation_wipe_and_decline(self):
        from app import auth as collab_auth
        from app.store import now as store_now

        with connect(True) as db:
            db.execute(
                "INSERT INTO collab_users(username,display_name,role,password_hash,active,created_at) VALUES(?,?,?,?,1,?)",
                ("pilot2", "飞手 02", "pilot", collab_auth._hash_password("pilot123"), store_now()),
            )
        pilot2_token, pilot2 = self.login("pilot2", "pilot123")
        self.client.cookies.clear()

        order = self.new_order()
        oid = order["id"]
        d = self.act(self.admin_token, oid, "ASSIGN", 1, {"pilot_id": self.pilot_user["id"]})
        d = self.act(self.pilot_token, oid, "ACCEPT", d["version"])
        draft_a = self.upload(self.pilot_token, oid, self.photo((20, 180, 120)), client_uuid=self.key("draft-a"))
        self.assertEqual(self.detail(self.pilot_token, oid)["draft_count"], 1)

        # 改派必须填原因且不能改派给同一人
        r = self.client.post(
            f"/api/collab/orders/{oid}/actions",
            headers=self.auth(self.admin_token),
            json={
                "action": "REASSIGN",
                "expected_version": d["version"],
                "idempotency_key": self.key("reassign-empty"),
                "payload": {"pilot_id": pilot2["id"], "reason": ""},
            },
        )
        self.assertEqual(r.status_code, 400)
        r = self.client.post(
            f"/api/collab/orders/{oid}/actions",
            headers=self.auth(self.admin_token),
            json={
                "action": "REASSIGN",
                "expected_version": d["version"],
                "idempotency_key": self.key("reassign-same"),
                "payload": {"pilot_id": self.pilot_user["id"], "reason": "测试同人"},
            },
        )
        self.assertEqual(r.status_code, 400)

        d = self.act(
            self.admin_token,
            oid,
            "REASSIGN",
            d["version"],
            {"pilot_id": pilot2["id"], "reason": "原飞手临时无法到场"},
        )
        self.assertEqual((d["status"], d["assignee"]["id"]), ("ASSIGNED", pilot2["id"]))
        self.assertEqual(d["draft_count"], 0)
        self.assertEqual(len([e for e in d["events"] if e["event_type"] == "REASSIGN"]), 1)
        self.assertEqual(
            next(e for e in d["events"] if e["event_type"] == "REASSIGN")["note"], "原飞手临时无法到场"
        )

        # 旧飞手立即失去访问与上传权限，旧草稿不会带给新飞手
        self.assertEqual(self.detail(self.pilot_token, oid, expect=403)["code"], "FORBIDDEN")
        r = self.client.post(
            f"/api/collab/orders/{oid}/evidence",
            headers=self.auth(self.pilot_token),
            files={"file": ("late.jpg", self.photo((90, 90, 90)), "image/jpeg")},
        )
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["code"], "NOT_ASSIGNEE")
        old_pilot_act = self.act(self.pilot_token, oid, "ACCEPT", d["version"], expect=409)
        self.assertEqual(old_pilot_act["code"], "NOT_ASSIGNEE")

        p2_view = self.detail(pilot2_token, oid)
        self.assertEqual(p2_view["draft_evidence"], [])
        self.assertEqual(p2_view["available_actions"], ["ACCEPT", "DECLINE"])
        self.assertEqual(self.overview(self.pilot_token)["orders"], [])

        # 新飞手接单、上传、提交；旧飞手草稿不在新提交里
        d = self.act(pilot2_token, oid, "ACCEPT", p2_view["version"])
        raw_b = self.photo((210, 70, 130))
        ev_b = self.upload(pilot2_token, oid, raw_b, client_uuid=self.key("draft-b"))
        d = self.act(pilot2_token, oid, "SUBMIT", d["version"], {"evidence_ids": [ev_b["id"]], "note": "新飞手完成清理"})
        self.assertEqual(d["status"], "PENDING_REVIEW")
        sub = d["submissions"][0]
        self.assertEqual([e["id"] for e in sub["evidence"]], [ev_b["id"]])
        self.assertNotIn(draft_a["id"], [e["id"] for e in sub["evidence"]])

        # 飞手撤回后重新提交，形成新的 attempt
        d = self.act(pilot2_token, oid, "WITHDRAW", d["version"], {"reason": "照片角度不清楚"})
        self.assertEqual(d["status"], "IN_PROGRESS")
        self.assertEqual(d["latest_submission"]["status"], "WITHDRAWN")
        self.assertEqual(d["draft_evidence"], [])
        ev_c = self.upload(pilot2_token, oid, self.photo((60, 60, 200)), client_uuid=self.key("draft-c"))
        d = self.act(pilot2_token, oid, "SUBMIT", d["version"], {"evidence_ids": [ev_c["id"]], "note": "补拍"})
        self.assertEqual(d["latest_submission"]["attempt_no"], 2)

        # 退回 -> 改派给旧飞手 -> 飞手拒单 -> 重新派单 -> 管理员撤回指派
        d = self.act(self.admin_token, oid, "REJECT", d["version"], {"comment": "补拍仍不清晰"})
        self.assertEqual(d["status"], "REJECTED")
        d = self.act(
            self.admin_token,
            oid,
            "REASSIGN",
            d["version"],
            {"pilot_id": self.pilot_user["id"], "reason": "退回后由原飞手整改"},
        )
        self.assertEqual(d["status"], "ASSIGNED")
        p_view = self.detail(self.pilot_token, oid)
        d = self.act(self.pilot_token, oid, "DECLINE", p_view["version"], {"reason": "现场封闭无法进入"})
        self.assertEqual((d["status"], d["assignee"]), ("PENDING_DISPATCH", None))
        self.assertEqual(d["events"][-1]["event_type"], "DECLINE")
        self.assertEqual(d["events"][-1]["note"], "现场封闭无法进入")
        self.assertEqual(self.overview(self.pilot_token)["orders"], [])

        d = self.act(self.admin_token, oid, "ASSIGN", d["version"], {"pilot_id": pilot2["id"]})
        self.assertEqual(d["status"], "ASSIGNED")
        d = self.act(self.admin_token, oid, "UNASSIGN", d["version"], {"reason": "天气原因暂停作业"})
        self.assertEqual((d["status"], d["assignee"]), ("PENDING_DISPATCH", None))
        self.assertEqual(d["events"][-1]["event_type"], "UNASSIGN")
        self.assertEqual(d["events"][-1]["note"], "天气原因暂停作业")

    def test_legacy_order_pilot_dispatch_and_sync(self):
        from app import auth as collab_auth
        from app.store import now as store_now

        admin_ov = self.overview(self.admin_token)
        seeded = admin_ov["orders"][0]
        iid = seeded["source_issue_id"]
        self.assertTrue(iid)
        snap = self.client.get(f"/api/m/{MID}", headers=self.auth(self.admin_token)).json()
        issue = next(i for i in snap["issues"] if i["id"] == iid)
        self.assertEqual(issue["pilot_order"]["id"], seeded["id"])
        self.assertEqual([p["id"] for p in snap["pilots"]], [self.pilot_user["id"]])

        # 飞手无权重派
        r = self.client.post(
            f"/api/issue/{iid}/pilot", headers=self.auth(self.pilot_token), json={"pilot_id": self.pilot_user["id"]}
        )
        self.assertEqual(r.status_code, 403)

        # 旧处置工单中派单飞手：按需复用/生成协同工单，并同步飞手状态
        r = self.client.post(
            f"/api/issue/{iid}/pilot",
            headers=self.auth(self.admin_token),
            json={"pilot_id": self.pilot_user["id"], "note": "请携带编织袋到场清理"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertIn("飞手 01", body["message"])
        oid = body["order_id"]
        self.assertEqual(body["order"]["status"], "ASSIGNED")
        self.assertEqual(body["order"]["assignee"]["id"], self.pilot_user["id"])
        snap = self.client.get(f"/api/m/{MID}", headers=self.auth(self.admin_token)).json()
        issue = next(i for i in snap["issues"] if i["id"] == iid)
        self.assertEqual(issue["pilot_order"]["pilot_id"], self.pilot_user["id"])
        self.assertEqual(issue["pilot_order"]["status"], "ASSIGNED")
        self.assertNotEqual(issue["stage"], "待派单")
        self.assertTrue(
            any(
                l["op"] == "派单飞手" and l["extra"].get("pilot_name") == "飞手 01"
                for l in snap["logs"]
            )
        )

        # 飞手端实时可见，接单后旧工单同步状态
        self.assertTrue(any(o["id"] == oid for o in self.overview(self.pilot_token)["orders"]))
        d = self.detail(self.pilot_token, oid)
        d = self.act(self.pilot_token, oid, "ACCEPT", d["version"])
        self.assertEqual(d["status"], "IN_PROGRESS")
        snap = self.client.get(f"/api/m/{MID}", headers=self.auth(self.admin_token)).json()
        issue = next(i for i in snap["issues"] if i["id"] == iid)
        self.assertEqual(issue["pilot_order"]["status"], "IN_PROGRESS")
        self.assertTrue(any(l["op"] == "飞手接单" for l in snap["logs"]))

        # 重复派同一飞手给出幂等提示，不重复变更版本
        r = self.client.post(
            f"/api/issue/{iid}/pilot", headers=self.auth(self.admin_token), json={"pilot_id": self.pilot_user["id"]}
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("无需重复派单", r.json()["message"])
        self.assertEqual(r.json()["order"]["version"], d["version"])

        # 新增飞手 02 并改派
        with connect(True) as db:
            db.execute(
                "INSERT INTO collab_users(username,display_name,role,password_hash,active,created_at) VALUES(?,?,?,?,1,?)",
                ("pilot2", "飞手 02", "pilot", collab_auth._hash_password("pilot123"), store_now()),
            )
        pilot2_token, pilot2_user = self.login("pilot2", "pilot123")
        self.client.cookies.clear()
        r = self.client.post(
            f"/api/issue/{iid}/pilot",
            headers=self.auth(self.admin_token),
            json={"pilot_id": pilot2_user["id"], "note": "原飞手临时无法到场"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("改派", r.json()["message"])
        self.assertEqual(r.json()["order"]["assignee"]["id"], pilot2_user["id"])
        snap = self.client.get(f"/api/m/{MID}", headers=self.auth(self.admin_token)).json()
        issue = next(i for i in snap["issues"] if i["id"] == iid)
        self.assertEqual(issue["pilot_order"]["pilot_id"], pilot2_user["id"])
        self.assertEqual(issue["pilot_order"]["status"], "ASSIGNED")
        self.assertTrue(any(l["op"] == "改派飞手" for l in snap["logs"]))

        # 飞手提交 -> 旧工单同步待复查；管理员协同销号 -> 旧工单同步已销号
        d = self.detail(pilot2_token, oid)
        d = self.act(pilot2_token, oid, "ACCEPT", d["version"])
        ev = self.upload(pilot2_token, oid, self.photo((90, 160, 60)), client_uuid=self.key("legacy-ev"))
        d = self.act(
            pilot2_token, oid, "SUBMIT", d["version"], {"evidence_ids": [ev["id"]], "note": "清理完成"}
        )
        snap = self.client.get(f"/api/m/{MID}", headers=self.auth(self.admin_token)).json()
        issue = next(i for i in snap["issues"] if i["id"] == iid)
        self.assertEqual(issue["stage"], "待复查")
        self.assertEqual(issue["pilot_order"]["status"], "PENDING_REVIEW")
        self.assertTrue(issue["pilot_order"]["version"] >= d["version"])
        latest = issue["pilot_order"]["latest_submission"]
        self.assertEqual(latest["status"], "PENDING_REVIEW")
        self.assertEqual(len(latest["evidence"]), 1)
        self.assertTrue(latest["evidence"][0]["url"].startswith("/api/collab/evidence/"))
        # 协同工单待复核时，旧工单接口不能绕过协同直接销号
        legacy = self.client.post(
            f"/api/issue/{iid}/state",
            json={"op": "通过", "actor": "调度管理员", "note": "旧入口销号", "visible": True},
        )
        self.assertEqual(legacy.status_code, 400, legacy.text)
        self.assertIn("协同工单", legacy.json()["detail"])
        d = self.act(
            self.admin_token,
            oid,
            "APPROVE_CLOSE",
            d["version"],
            {"confirmed_clean": True, "comment": "前后对比干净"},
        )
        self.assertEqual(d["status"], "CLOSED")
        snap = self.client.get(f"/api/m/{MID}", headers=self.auth(self.admin_token)).json()
        issue = next(i for i in snap["issues"] if i["id"] == iid)
        self.assertEqual(issue["state"], "已销号")
        self.assertEqual(issue["stage"], "已销号")
        self.assertEqual(issue["pilot_order"]["status"], "CLOSED")
        self.assertTrue(
            any(l["op"] == "通过" and l["extra"].get("via") == "collab" for l in snap["logs"])
        )

    def test_legacy_order_dispatch_creates_collab_order(self):
        # W-002 这类还没有关联协同工单的旧工单，派单飞手时应自动新建协同工单
        snap = self.client.get(f"/api/m/{MID}", headers=self.auth(self.admin_token)).json()
        issue = next(i for i in snap["issues"] if not i["pilot_order"] and i["stage"] == "待派单")
        before_orders = self.overview(self.admin_token)["orders"]
        r = self.client.post(
            f"/api/issue/{issue['id']}/pilot",
            headers=self.auth(self.admin_token),
            json={"pilot_id": self.pilot_user["id"], "note": "新建协同任务"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertNotIn(body["order_id"], [o["id"] for o in before_orders])
        self.assertEqual(body["order"]["status"], "ASSIGNED")
        self.assertEqual(body["order"]["source_issue_id"], issue["id"])
        self.assertEqual(body["order"]["assignee"]["id"], self.pilot_user["id"])
        snap = self.client.get(f"/api/m/{MID}", headers=self.auth(self.admin_token)).json()
        updated = next(i for i in snap["issues"] if i["id"] == issue["id"])
        self.assertEqual(updated["pilot_order"]["id"], body["order_id"])
        self.assertEqual(updated["pilot_order"]["pilot_id"], self.pilot_user["id"])
        self.assertEqual(updated["pilot_order"]["status"], "ASSIGNED")
        self.assertNotEqual(updated["stage"], "待派单")
        # 飞手端能看到新任务
        self.assertTrue(any(o["id"] == body["order_id"] for o in self.overview(self.pilot_token)["orders"]))

    def test_legacy_order_batch_dispatch_scope_and_location(self):
        from app.store import now as store_now

        snap = self.client.get(f"/api/m/{MID}", headers=self.auth(self.admin_token)).json()
        issue1 = next(i for i in snap["issues"] if i["pilot_order"])
        issue2 = next(i for i in snap["issues"] if not i["pilot_order"])
        stamp = store_now()

        # 补充一个同类别点位和一个已归档点位，用于验证按类别筛选与跳过规则
        with connect(True) as db:
            cur = db.execute(
                """INSERT INTO issues(pit,mid,label,state,owner,due,point,volume,created,updated)
                   VALUES('DEMO',?,?,'待处置','','',?,NULL,?,?)""",
                (MID, "包装混合堆", json.dumps({"xyz": [1.25, -2.5, 0.4], "model": "models/pit.obj", "kind": "补充点位"}), stamp, stamp),
            )
            extra_id = cur.lastrowid
            cur = db.execute(
                """INSERT INTO issues(pit,mid,label,state,owner,due,point,volume,created,updated)
                   VALUES('DEMO',?,'包装混合堆','已销号','','',?,NULL,?,?)""",
                (MID, json.dumps({"xyz": [9, 9, 0.2]}), stamp, stamp),
            )
            archived_id = cur.lastrowid

        # 按单个垃圾类别派单：同类别两个可派点位都生成/复用协同工单
        note = "请按模型坐标和红框位置到场清理，携带编织袋"
        r = self.client.post(
            f"/api/issue/{issue1['id']}/pilot",
            headers=self.auth(self.admin_token),
            json={"pilot_id": self.pilot_user["id"], "note": note, "scope": "category", "category": "包装混合堆"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["scope"], "category")
        self.assertEqual(body["count"], 2)
        self.assertEqual(body["order_id"], issue1["pilot_order"]["id"])
        self.assertEqual(body["order"]["source_issue_id"], issue1["id"])
        self.assertEqual(len(body["skipped"]), 1)
        self.assertEqual(body["skipped"][0]["issue_id"], archived_id)
        self.assertEqual(body["skipped"][0]["reason"], "已归档")

        loc = body["order"]["cleanup_location"]
        self.assertEqual(loc["label"], "包装混合堆")
        self.assertEqual(loc["pit"], "DEMO")
        self.assertEqual(loc["region"], "喀斯特地貌教学样区")
        self.assertTrue(loc["has_point"])
        self.assertEqual((loc["coordinates"]["x"], loc["coordinates"]["y"], loc["coordinates"]["z"]), (-2.0, 1.0, 0.31))
        self.assertEqual(loc["batch"], "2026-05-08")
        self.assertEqual(loc["image_name"], "01_A.jpg")
        self.assertIn("X -2.00 m", loc["coordinate_text"])
        self.assertEqual(body["order"]["dispatch_note"], note)
        self.assertEqual(body["order"]["dispatched_by"], "调度管理员")
        self.assertTrue(body["order"]["dispatched_at"])

        orders = {o["source_issue_id"]: o for o in body["orders"]}
        self.assertEqual(set(orders), {issue1["id"], extra_id})
        extra_detail = self.detail(self.pilot_token, orders[extra_id]["id"])
        extra_loc = extra_detail["cleanup_location"]
        self.assertEqual(extra_loc["label"], "包装混合堆")
        self.assertEqual((extra_loc["coordinates"]["x"], extra_loc["coordinates"]["y"], extra_loc["coordinates"]["z"]), (1.25, -2.5, 0.4))
        self.assertEqual(extra_detail["dispatch_note"], note)
        pilot_orders = self.overview(self.pilot_token)["orders"]
        self.assertEqual({o["source_issue_id"] for o in pilot_orders}, {issue1["id"], extra_id})

        # 不存在的类别不可派单
        r = self.client.post(
            f"/api/issue/{issue1['id']}/pilot",
            headers=self.auth(self.admin_token),
            json={"pilot_id": self.pilot_user["id"], "scope": "category", "category": "不存在的类别"},
        )
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["code"], "NO_DISPATCHABLE")

        # 派单范围=所有垃圾识别区域：新点位自动建单派单，已派同一飞手的点位保持，已销号跳过
        with connect(True) as db:
            cur = db.execute(
                """INSERT INTO issues(pit,mid,label,state,owner,due,point,volume,created,updated)
                   VALUES('DEMO',?,'高饱和色斑','待处置','','',?,NULL,?,?)""",
                (MID, json.dumps({"xyz": [-1.5, 2.2, 0.5]}), stamp, stamp),
            )
            third_id = cur.lastrowid
        r = self.client.post(
            f"/api/issue/{issue2['id']}/pilot",
            headers=self.auth(self.admin_token),
            json={"pilot_id": self.pilot_user["id"], "note": "统一清理全部识别点位", "scope": "all"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["scope"], "all")
        self.assertEqual(body["count"], 4)
        self.assertEqual(body["order_id"], next(o["id"] for o in body["orders"] if o["source_issue_id"] == issue2["id"]))
        self.assertEqual(body["order"]["source_issue_id"], issue2["id"])
        self.assertEqual(len(body["skipped"]), 1)
        self.assertEqual(body["skipped"][0]["issue_id"], archived_id)
        self.assertEqual(body["skipped"][0]["reason"], "已归档")
        self.assertIn("共 4 个清理点", body["message"])
        self.assertIn("跳过 1 个不可派单点", body["message"])
        self.assertEqual({o["source_issue_id"] for o in body["orders"]}, {issue1["id"], issue2["id"], extra_id, third_id})
        actions = {x["issue_id"]: x["action"] for x in body["results"]}
        self.assertEqual(actions[issue1["id"]], "NONE")
        self.assertEqual(actions[extra_id], "NONE")
        self.assertEqual(actions[issue2["id"]], "ASSIGN")
        self.assertEqual(actions[third_id], "ASSIGN")

        primary_loc = body["order"]["cleanup_location"]
        self.assertEqual((primary_loc["coordinates"]["x"], primary_loc["coordinates"]["y"], primary_loc["coordinates"]["z"]), (5.64, -3.8, 0.1))
        self.assertEqual(body["order"]["dispatch_note"], "统一清理全部识别点位")
        third_detail = self.detail(self.pilot_token, next(o["id"] for o in body["orders"] if o["source_issue_id"] == third_id))
        self.assertEqual(third_detail["cleanup_location"]["label"], "高饱和色斑")
        self.assertEqual(third_detail["cleanup_location"]["coordinates"]["x"], -1.5)
        self.assertEqual(third_detail["dispatch_note"], "统一清理全部识别点位")
        self.assertEqual(len(self.overview(self.pilot_token)["orders"]), 4)

    def test_cleanup_location_fallback_for_candidate_order(self):
        order = self.new_order()
        oid = order["id"]
        note = "清理点在水潭西侧，请携带夹钳和垃圾袋"
        d = self.act(self.admin_token, oid, "ASSIGN", order["version"], {"pilot_id": self.pilot_user["id"], "note": note})
        loc = d["cleanup_location"]
        self.assertFalse(loc["has_point"])
        self.assertIsNone(loc["coordinates"])
        self.assertEqual(loc["coordinate_text"], "")
        self.assertEqual(loc["label"], order["label"])
        self.assertTrue(loc["batch"])
        self.assertTrue(loc["image_name"])
        self.assertEqual(loc["region"], "喀斯特地貌教学样区")
        self.assertEqual(d["dispatch_note"], note)
        self.assertEqual(d["dispatched_by"], "调度管理员")
        # 飞手接单前即可拿到同样的清理点位置与派单说明
        p = self.detail(self.pilot_token, oid)
        self.assertEqual(p["cleanup_location"]["image_name"], loc["image_name"])
        self.assertEqual(p["dispatch_note"], note)
        self.assertEqual(p["before"]["url"], loc["image_url"])

    def test_delete_collab_order_restores_candidate_and_linked_issue_state(self):
        from app.collab import UPLOAD_DIR

        # 1) 管理员删除 AI 候选点生成的协同工单：权限、级联清理、候选点恢复
        body, box_id, cand_key = self.confirm_candidate()
        order = body["order"]
        oid = order["id"]
        d = self.act(self.admin_token, oid, "ASSIGN", order["version"], {"pilot_id": self.pilot_user["id"]})
        d = self.act(self.pilot_token, oid, "ACCEPT", d["version"])
        ev = self.upload(self.pilot_token, oid, self.photo((40, 150, 90)), client_uuid=self.key("del-ev"))
        d = self.act(self.pilot_token, oid, "SUBMIT", d["version"], {"evidence_ids": [ev["id"]], "note": "待删除测试"})
        self.assertEqual(d["status"], "PENDING_REVIEW")
        self.assertTrue((UPLOAD_DIR / str(oid)).is_dir())
        self.assertNotIn(box_id, [c["box_id"] for c in self.overview(self.admin_token)["candidates"]])

        r = self.client.delete(f"/api/collab/orders/{oid}", headers=self.auth(self.pilot_token))
        self.assertEqual(r.status_code, 403)
        r = self.client.delete(f"/api/collab/orders/{oid}", headers=self.auth(self.admin_token))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["deleted_order_id"], oid)
        self.assertEqual(r.json()["restored_candidates"], 1)
        self.assertEqual(self.detail(self.admin_token, oid, expect=404)["detail"], "工单不存在")
        ov = self.overview(self.admin_token)
        self.assertNotIn(oid, [o["id"] for o in ov["orders"]])
        self.assertIn(box_id, [c["box_id"] for c in ov["candidates"]])
        with connect() as db:
            for table in ("collab_evidence", "collab_submissions", "collab_assignments", "collab_events"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table} WHERE order_id=?", (oid,)).fetchone()[0], 0)
        self.assertFalse((UPLOAD_DIR / str(oid)).exists())
        # 旧幂等键已清理，重新确认候选会生成新工单而不是返回已删除工单
        r = self.client.post(
            f"/api/collab/candidates/{box_id}/confirm",
            headers=self.auth(self.admin_token),
            json={"idempotency_key": cand_key},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotEqual(r.json()["order"]["id"], oid)

        # 2) 删除来自旧处置工单的协同工单：旧工单保留，待复查回到待处置并可重新派单
        ov = self.overview(self.admin_token)
        linked = next(o for o in ov["orders"] if o.get("source_issue_id"))
        iid = linked["source_issue_id"]
        d = self.detail(self.admin_token, linked["id"])
        d = self.act(self.admin_token, linked["id"], "ASSIGN", d["version"], {"pilot_id": self.pilot_user["id"]})
        d = self.act(self.pilot_token, linked["id"], "ACCEPT", d["version"])
        ev = self.upload(self.pilot_token, linked["id"], self.photo((120, 80, 160)), client_uuid=self.key("del-legacy-ev"))
        d = self.act(self.pilot_token, linked["id"], "SUBMIT", d["version"], {"evidence_ids": [ev["id"]], "note": "清理完成"})
        snap = self.client.get(f"/api/m/{MID}", headers=self.auth(self.admin_token)).json()
        issue = next(i for i in snap["issues"] if i["id"] == iid)
        self.assertEqual(issue["stage"], "待复查")
        r = self.client.delete(f"/api/collab/orders/{linked['id']}", headers=self.auth(self.admin_token))
        self.assertEqual(r.status_code, 200, r.text)
        snap = self.client.get(f"/api/m/{MID}", headers=self.auth(self.admin_token)).json()
        issue = next(i for i in snap["issues"] if i["id"] == iid)
        self.assertEqual(issue["state"], "待处置")
        self.assertEqual(issue["stage"], "待处置")
        self.assertIsNone(issue["pilot_order"])
        self.assertTrue(any(l["op"] == "删除协同工单" and "回到待处置" in l["note"] for l in snap["logs"]))
        self.assertFalse((UPLOAD_DIR / str(linked["id"])).exists())

    def test_delete_legacy_issue_cascades_order_and_unlinks_boxes(self):
        from app.collab import UPLOAD_DIR

        ov = self.overview(self.admin_token)
        seeded = next(o for o in ov["orders"] if o.get("source_issue_id"))
        oid = seeded["id"]
        iid = seeded["source_issue_id"]
        d = self.detail(self.admin_token, oid)
        d = self.act(self.admin_token, oid, "ASSIGN", d["version"], {"pilot_id": self.pilot_user["id"]})
        d = self.act(self.pilot_token, oid, "ACCEPT", d["version"])
        ev = self.upload(self.pilot_token, oid, self.photo((200, 150, 40)), client_uuid=self.key("del-issue-ev"))
        self.act(self.pilot_token, oid, "SUBMIT", d["version"], {"evidence_ids": [ev["id"]], "note": "清理完成"})
        self.assertTrue((UPLOAD_DIR / str(oid)).is_dir())

        snap = self.client.get(f"/api/m/{MID}", headers=self.auth(self.admin_token)).json()
        linked_box_ids = [b["id"] for b in snap["boxes"] if b["issue"] == iid]
        self.assertTrue(linked_box_ids)

        r = self.client.delete(f"/api/issue/{iid}", headers=self.auth(self.pilot_token))
        self.assertEqual(r.status_code, 403)
        r = self.client.delete(f"/api/issue/{iid}", headers=self.auth(self.admin_token))
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["deleted_issue_id"], iid)
        self.assertIn(f"W-{iid:03d}", body["message"])
        self.assertEqual([o["id"] for o in body["deleted_orders"]], [oid])

        snap = self.client.get(f"/api/m/{MID}", headers=self.auth(self.admin_token)).json()
        self.assertNotIn(iid, [s["id"] for s in snap["issues"]])
        self.assertEqual(len(snap["issues"]), 1)
        self.assertFalse(any(l["issue"] == iid for l in snap["logs"]))
        for box in snap["boxes"]:
            if box["id"] in linked_box_ids:
                self.assertIsNone(box["issue"])
                self.assertEqual(box["state"], "待复核")
        self.assertEqual(self.detail(self.admin_token, oid, expect=404)["detail"], "工单不存在")
        self.assertNotIn(oid, [o["id"] for o in self.overview(self.admin_token)["orders"]])
        self.assertFalse((UPLOAD_DIR / str(oid)).exists())
        r = self.client.delete(f"/api/issue/{iid}", headers=self.auth(self.admin_token))
        self.assertEqual(r.status_code, 404)

    def test_websocket_broadcast_and_presence(self):
        from starlette.websockets import WebSocketDisconnect

        order = self.new_order()
        oid = order["id"]

        # 未登录 WS 被拒绝
        with self.assertRaises(WebSocketDisconnect) as ctx:
            with self.client.websocket_connect("/ws/collab"):
                pass
        self.assertEqual(ctx.exception.code, 4401)

        with self.client.websocket_connect(f"/ws/collab?token={self.pilot_token}") as ws:
            ready = None
            for _ in range(5):
                msg = ws.receive_json()
                if msg.get("type") == "ready":
                    ready = msg
                    break
            self.assertIsNotNone(ready)
            self.assertEqual(ready["user"]["id"], self.pilot_user["id"])
            self.assertIn(self.pilot_user["id"], ready["online_user_ids"])

            ov = self.overview(self.admin_token)
            pilot_card = next(p for p in ov["pilots"] if p["id"] == self.pilot_user["id"])
            self.assertTrue(pilot_card["online"])

            # 管理员派单后，飞手连接收到 order.changed 通知
            d = self.act(self.admin_token, oid, "ASSIGN", 1, {"pilot_id": self.pilot_user["id"]})
            changed = None
            for _ in range(8):
                msg = ws.receive_json()
                if msg.get("type") == "order.changed":
                    changed = msg
                    break
            self.assertIsNotNone(changed)
            self.assertEqual(changed["order_id"], oid)
            self.assertEqual(changed["version"], 2)
            self.assertEqual(changed["action"], "ASSIGN")
            self.assertEqual(changed["code"], order["code"])
            self.assertEqual(changed["actor"]["id"], self.admin_user["id"])

            ws.send_text("ping")
            pong = None
            for _ in range(8):
                msg = ws.receive_json()
                if msg.get("type") == "pong":
                    pong = msg
                    break
            self.assertIsNotNone(pong)

    # ---- survey tasks (建模采集闭环) --------------------------------------

    def survey_create(self, token=None, expect=200, **overrides):
        payload = {
            "idempotency_key": self.key("survey"),
            "pit_id": "TK-006",
            "pit_title": "鹿院坪天坑",
            "region": "恩施市板桥镇",
            "owner": "恩施职业技术学院",
            "batch": "2026-12-20",
            "location": "天坑北侧观景台至坑底、溶洞口 50m 范围",
            "task_types": ["三维建模", "照片采集"],
            "requirements": "绕天坑拍正射照片，导出 OBJ/点云/KML/AT 后回传",
            "due": "2026-12-21",
            "pilot_id": self.pilot_user["id"],
        }
        payload.update(overrides)
        r = self.client.post("/api/collab/survey-tasks", headers=self.auth(token or self.admin_token), json=payload)
        self.assertEqual(r.status_code, expect, r.text)
        return r.json()

    def survey_action(self, token, tid, action, version, payload=None, expect=200):
        r = self.client.post(
            f"/api/collab/survey-tasks/{tid}/actions",
            headers=self.auth(token),
            json={
                "action": action,
                "expected_version": version,
                "idempotency_key": self.key(action),
                "payload": payload or {},
            },
        )
        self.assertEqual(r.status_code, expect, f"{action}: {r.text}")
        return r.json()

    def survey_get(self, token, tid, expect=200):
        r = self.client.get(f"/api/collab/survey-tasks/{tid}", headers=self.auth(token))
        self.assertEqual(r.status_code, expect, r.text)
        return r.json()

    def survey_upload(self, token, tid, files, expect=200):
        r = self.client.post(f"/api/collab/survey-tasks/{tid}/files", headers=self.auth(token), files=files)
        self.assertEqual(r.status_code, expect, r.text)
        return r.json()

    @staticmethod
    def survey_zip(payloads):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name, text in payloads.items():
                z.writestr(name, text)
        return buf.getvalue()

    def test_survey_task_full_flow_ingest_and_review(self):
        jpg = self.photo((40, 130, 210))
        jpg2 = self.photo((200, 90, 40))
        surface = "x,y,z\n" + "".join(f"{x},{y},0.0\n" for x in range(3) for y in range(3))
        zip_bytes = self.survey_zip(
            {
                "models/pit.obj": "o pit\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n",
                "geometry/surface.csv": surface,
                "kml/area.kml": '<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>天坑采集范围</name></Document></kml>',
                "AT/cameras.json": json.dumps({"images/scene.jpg": {"size": [640, 480], "model": "models/pit.obj"}}),
                "notes.doc": "不支持的说明文件应被跳过",
            }
        )

        # 非管理员不能创建采集任务；DEMO 与新天坑缺少名称均被拒绝
        r = self.client.post(
            "/api/collab/survey-tasks",
            headers=self.auth(self.pilot_token),
            json={"idempotency_key": self.key("pilot-create"), "pit_id": "TK-006", "batch": "2026-12-20", "location": "坑底"},
        )
        self.assertEqual(r.status_code, 403, r.text)
        bad = self.survey_create(pit_id="DEMO", batch="2026-12-20", expect=400)
        self.assertEqual(bad["code"], "RESERVED_PIT")
        bad = self.survey_create(pit_id="TK-007", pit_title="", batch="2026-12-20", expect=400)
        self.assertEqual(bad["code"], "TITLE_REQUIRED")

        task = self.survey_create(batch="2026-12-20")
        tid = task["id"]
        self.assertTrue(task["code"].startswith("SC-"))
        self.assertEqual((task["status"], task["assignee"]["id"], task["batch"]), ("ASSIGNED", self.pilot_user["id"], "2026-12-20"))
        self.assertIn("REASSIGN", task["available_actions"])
        self.assertIn("UNASSIGN", task["available_actions"])
        # 创建任务时即在对应天坑/批次下建立目录与 mission.json
        bdir = DATA / "TK-006" / "2026-12-20"
        for folder in ("images", "models", "geometry", "kml", "AT"):
            self.assertTrue((bdir / folder).is_dir(), folder)
        self.assertTrue((bdir / "mission.json").is_file())
        pit_meta = json.loads((DATA / "TK-006" / "pit.json").read_text(encoding="utf-8"))
        self.assertEqual((pit_meta["title"], pit_meta["region"]), ("鹿院坪天坑", "恩施市板桥镇"))
        # 同天坑同批次存在进行中任务时拒绝重复创建
        busy = self.survey_create(batch="2026-12-20", expect=409)
        self.assertEqual(busy["code"], "BATCH_BUSY")

        # 飞手概览能看到派给自己的任务；未接单前不能上传
        pov = self.overview(self.pilot_token)
        self.assertTrue(any(t["id"] == tid and t["location"] == task["location"] for t in pov["survey_tasks"]))
        self.assertIn("survey_pits", self.overview(self.admin_token))
        pre = self.survey_upload(
            self.pilot_token, tid, [("files", ("scene.jpg", jpg, "image/jpeg"))], expect=409
        )
        self.assertEqual(pre["code"], "INVALID_STATE")

        # 接单 → 上传单文件 + ZIP，系统自动分类到五个目录
        d = self.survey_action(self.pilot_token, tid, "ACCEPT", task["version"])
        self.assertEqual(d["status"], "IN_PROGRESS")
        self.assertEqual(self.survey_action(self.admin_token, tid, "ASSIGN", d["version"], {"pilot_id": self.pilot_user["id"]}, expect=409)["code"], "INVALID_ACTION")
        up = self.survey_upload(
            self.pilot_token,
            tid,
            [
                ("files", ("scene.jpg", jpg, "image/jpeg")),
                ("files", ("model.zip", zip_bytes, "application/zip")),
            ],
        )
        self.assertTrue(up["ok"])
        self.assertEqual(sorted(x["category"] for x in up["saved"]), ["AT", "geometry", "images", "kml", "models"])
        self.assertTrue(any(x["name"] == "notes.doc" for x in up["skipped"]))
        draft_files = up["task"]["draft_files"]
        self.assertEqual(len(draft_files), 5)
        img_draft = next(f for f in draft_files if f["category"] == "images")
        raw = self.client.get(img_draft["url"], headers=self.auth(self.pilot_token))
        self.assertEqual(raw.status_code, 200)
        self.assertEqual(raw.content, jpg)
        # 相同内容重复上传被跳过；草稿可移除
        dup = self.survey_upload(self.pilot_token, tid, [("files", ("scene.jpg", jpg, "image/jpeg"))])
        self.assertEqual(len(dup["saved"]), 0)
        self.assertTrue(any(x["name"] == "scene.jpg" and "重复" in x["reason"] for x in dup["skipped"]))
        extra = self.survey_upload(
            self.pilot_token, tid, [("files", ("extra.kml", b"<kml/>", "application/xml"))]
        )
        extra_id = next(f["id"] for f in extra["task"]["draft_files"] if f["original_name"] == "extra.kml")
        r = self.client.delete(f"/api/collab/survey-tasks/{tid}/drafts/{extra_id}", headers=self.auth(self.pilot_token))
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual(len(d["draft_files"]), 5)

        # 提交 → 文件落位 data/TK-006/2026-12-20/{images,models,geometry,kml,AT} 并自动扫描入库
        sub = self.survey_action(
            self.pilot_token, tid, "SUBMIT", d["version"], {"note": "已完成天坑建模与照片采集"}
        )
        self.assertEqual((sub["status"], len(sub["files"])), ("PENDING_REVIEW", 5))
        self.assertEqual((bdir / "images" / "scene.jpg").read_bytes(), jpg)
        for cat in ("images", "models", "geometry", "kml", "AT"):
            self.assertTrue(any(p.is_file() for p in (bdir / cat).iterdir()), cat)
        self.assertIsNotNone(sub["mission"])
        self.assertEqual(sub["mission"]["image_count"], 1)
        self.assertEqual(sub["mission"]["batch"], "2026-12-20")
        self.assertEqual(sub["storage_hint"].rstrip("/"), "data/TK-006/2026-12-20")
        self.assertIn("pit=TK-006", sub["studio_url"])
        self.assertIn("batch=2026-12-20", sub["studio_url"])
        meta = self.client.get("/api").json()
        tk6 = next(p for p in meta["pits"] if p["id"] == "TK-006")
        self.assertTrue(any(m["batch"] == "2026-12-20" and m["id"] == sub["mission"]["id"] for m in tk6["missions"]))

        # 权限与并发：飞手不能验收；旧版本返回 STALE_STATE 并带 current；退回必填原因
        self.assertEqual(
            self.survey_action(self.pilot_token, tid, "APPROVE", sub["version"], expect=409)["code"],
            "INVALID_ACTION",
        )
        stale = self.survey_action(self.admin_token, tid, "APPROVE", sub["version"] - 1, expect=409)
        self.assertEqual(stale["code"], "STALE_STATE")
        self.assertEqual(stale["current"]["status"], "PENDING_REVIEW")
        bad_reject = self.survey_action(self.admin_token, tid, "REJECT", sub["version"], {}, expect=400)
        self.assertEqual(bad_reject["code"], "BAD_REQUEST")
        d = self.survey_action(self.admin_token, tid, "REJECT", sub["version"], {"comment": "请补拍坑底照片"})
        self.assertEqual((d["status"], d["review_comment"]), ("REJECTED", "请补拍坑底照片"))

        # 退回后飞手补传照片并再次提交，管理员验收通过
        up2 = self.survey_upload(self.pilot_token, tid, [("files", ("pit-bottom.jpg", jpg2, "image/jpeg"))])
        self.assertEqual(len(up2["saved"]), 1)
        d = self.survey_action(
            self.pilot_token, tid, "SUBMIT", up2["task"]["version"], {"note": "已补拍坑底照片"}
        )
        self.assertEqual((d["status"], len(d["files"])), ("PENDING_REVIEW", 6))
        self.assertEqual((bdir / "images" / "pit-bottom.jpg").read_bytes(), jpg2)
        self.assertEqual(d["mission"]["image_count"], 2)
        # 验收前模拟 data 目录文件丢失：验收时应从提交备份恢复并重新入库扫描
        (bdir / "images" / "scene.jpg").unlink()
        done = self.survey_action(self.admin_token, tid, "APPROVE", d["version"], {"comment": "照片与模型齐全"})
        self.assertEqual(done["status"], "COMPLETED")
        self.assertEqual((bdir / "images" / "scene.jpg").read_bytes(), jpg)
        approve_ev = next(e for e in done["events"] if e["event_type"] == "APPROVE")
        self.assertEqual(approve_ev["payload"]["ingested"]["file_count"], 6)
        self.assertIn("images/scene.jpg", approve_ev["payload"]["ingested"]["restored"])
        self.assertEqual(done["storage"]["relative"], "data/TK-006/2026-12-20")
        self.assertEqual(done["storage"]["stored_count"], 6)
        self.assertTrue(done["storage"]["exists"])
        self.assertFalse((WORK / "survey_submitted" / f"task_{tid}").exists())
        self.assertEqual(done["reviewed_by_name"], self.admin_user["display_name"])
        event_types = [e["event_type"] for e in done["events"]]
        for needed in ("CREATE", "ASSIGN", "ACCEPT", "UPLOAD", "DELETE_FILE", "SUBMIT", "REJECT", "APPROVE"):
            self.assertIn(needed, event_types)
        # 完成同批次后可以再建新批次任务
        second = self.survey_create(pit_id="TK-006", pit_title="", batch="2026-12-21", pilot_id=None)
        self.assertEqual((second["status"], second["assignee"]), ("PENDING_DISPATCH", None))
        self.assertTrue((DATA / "TK-006" / "2026-12-21" / "images").is_dir())

    def test_survey_dispatch_reassign_decline_and_permissions(self):
        from app import auth as collab_auth
        from app.store import now as store_now

        with connect(True) as db:
            db.execute(
                "INSERT INTO collab_users(username,display_name,role,password_hash,active,created_at) VALUES(?,?,?,?,1,?)",
                ("pilot2", "飞手 02", "pilot", collab_auth._hash_password("pilot123"), store_now()),
            )
        pilot2_token, pilot2 = self.login("pilot2", "pilot123")
        self.client.cookies.clear()

        # 首次使用该天坑编号（带名称新建）+ 不指派飞手：任务待派单，不显示在其他飞手任务里
        task = self.survey_create(
            pit_id="TK-005",
            pit_title="花坪镇天坑",
            region="建始县花坪镇",
            owner="恩施职业技术学院",
            batch="2026-12-21",
            pilot_id=None,
            location="花坪镇天坑东侧陡坡",
        )
        tid = task["id"]
        self.assertEqual((task["status"], task["assignee"], task["pit_title"]), ("PENDING_DISPATCH", None, "花坪镇天坑"))
        self.assertFalse(any(t["id"] == tid for t in self.overview(self.pilot_token)["survey_tasks"]))
        # 未指派前可撤回吗？不可执行；需先指派
        self.assertEqual(
            self.survey_action(self.admin_token, tid, "ACCEPT", task["version"], expect=409)["code"],
            "INVALID_ACTION",
        )
        # 管理员指派
        d = self.survey_action(self.admin_token, tid, "ASSIGN", task["version"], {"pilot_id": self.pilot_user["id"], "note": "请尽快到场"})
        self.assertEqual((d["status"], d["assignee"]["id"]), ("ASSIGNED", self.pilot_user["id"]))
        self.assertTrue(any(t["id"] == tid for t in self.overview(self.pilot_token)["survey_tasks"]))
        # 非被指派飞手无权查看/接单
        self.assertEqual(self.survey_get(pilot2_token, tid, expect=403)["code"], "FORBIDDEN")
        self.assertEqual(
            self.survey_action(pilot2_token, tid, "ACCEPT", d["version"], expect=403)["code"],
            "FORBIDDEN",
        )
        # 飞手拒单必须填原因；拒单后回到待派单
        self.assertEqual(
            self.survey_action(self.pilot_token, tid, "DECLINE", d["version"], {}, expect=400)["code"],
            "BAD_REQUEST",
        )
        d = self.survey_action(self.pilot_token, tid, "DECLINE", d["version"], {"reason": "设备返厂维修"})
        self.assertEqual((d["status"], d["assignee"]), ("PENDING_DISPATCH", None))
        # 改派给飞手 02 并接单、上传草稿
        d = self.survey_action(self.admin_token, tid, "ASSIGN", d["version"], {"pilot_id": pilot2["id"]})
        self.assertEqual(d["assignee"]["id"], pilot2["id"])
        d = self.survey_action(pilot2_token, tid, "ACCEPT", d["version"])
        self.assertEqual(d["status"], "IN_PROGRESS")
        # 未上传文件不能提交
        self.assertEqual(
            self.survey_action(pilot2_token, tid, "SUBMIT", d["version"], {}, expect=400)["code"],
            "NO_FILES",
        )
        up = self.survey_upload(
            pilot2_token, tid, [("files", ("pit.jpg", self.photo((15, 90, 160)), "image/jpeg"))]
        )
        self.assertEqual(len(up["task"]["draft_files"]), 1)
        # 管理员撤回指派仅允许待接单状态
        self.assertEqual(
            self.survey_action(self.admin_token, tid, "UNASSIGN", up["task"]["version"], {}, expect=409)["code"],
            "INVALID_ACTION",
        )
        # 改派：不能改给同一人、必须填原因；改派后清空原飞手草稿
        self.assertEqual(
            self.survey_action(
                self.admin_token, tid, "REASSIGN", up["task"]["version"], {"pilot_id": pilot2["id"], "reason": "换人"}, expect=400
            )["code"],
            "INVALID_PILOT",
        )
        self.assertEqual(
            self.survey_action(
                self.admin_token, tid, "REASSIGN", up["task"]["version"], {"pilot_id": self.pilot_user["id"], "reason": ""}, expect=400
            )["code"],
            "BAD_REQUEST",
        )
        d = self.survey_action(
            self.admin_token,
            tid,
            "REASSIGN",
            up["task"]["version"],
            {"pilot_id": self.pilot_user["id"], "reason": "原飞手临时无法到场"},
        )
        self.assertEqual((d["status"], d["assignee"]["id"]), ("ASSIGNED", self.pilot_user["id"]))
        self.assertEqual(d["draft_count"], 0)
        # 原飞手失去访问权，新飞手看不到旧草稿
        self.assertEqual(self.survey_get(pilot2_token, tid, expect=403)["code"], "FORBIDDEN")
        mine = self.survey_get(self.pilot_token, tid)
        self.assertEqual(mine["draft_files"], [])
        # 新飞手接单后可撤回指派？IN_PROGRESS 不可撤回；先测试撤回只允许 ASSIGNED
        d = self.survey_action(self.pilot_token, tid, "ACCEPT", d["version"])
        self.assertEqual(d["status"], "IN_PROGRESS")
        self.assertEqual(
            self.survey_action(self.admin_token, tid, "UNASSIGN", d["version"], {}, expect=409)["code"],
            "INVALID_ACTION",
        )
        # 飞手不能替管理员验收或删除他人任务（当前仅一个指派飞手，验证角色限制）
        self.assertEqual(
            self.survey_action(self.pilot_token, tid, "APPROVE", d["version"], expect=409)["code"],
            "INVALID_ACTION",
        )
        # 在待接单阶段撤回指派后再重新指派（复用已有 TK-005，无需再填名称）
        t2 = self.survey_create(pit_id="TK-005", pit_title="", batch="2026-12-22", pilot_id=self.pilot_user["id"])
        d2 = self.survey_action(self.admin_token, t2["id"], "UNASSIGN", t2["version"], {"reason": "改期"})
        self.assertEqual((d2["status"], d2["assignee"]), ("PENDING_DISPATCH", None))
        self.assertFalse(any(t["id"] == t2["id"] for t in self.overview(self.pilot_token)["survey_tasks"]))


if __name__ == "__main__":
    unittest.main()
