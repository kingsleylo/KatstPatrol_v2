// Standalone offline viewers. Do not send coordinates or model files to external map services.
import * as T from "three";
import { OrbitControls } from "./three/OrbitControls.js";
import { OBJLoader } from "./three/OBJLoader.js";
import { MTLLoader } from "./three/MTLLoader.js";
import { PLYLoader } from "./three/PLYLoader.js";
import { GLTFLoader } from "./three/GLTFLoader.js";

const el = (tag, cls, content = "") => {
  const a = document.createElement(tag);
  a.className = cls;
  a.textContent = content;
  return a;
};
export const issueID = (n) => "W-" + String(n).padStart(3, "0");
function mark(host, issue, onSelect) {
  const b = el("button", "pin", issueID(issue.id));
  b.title = issue.label;
  if (issue.swatch) {
    b.style.setProperty("--cat", issue.swatch.color);
    b.style.setProperty("--cat-ink", issue.swatch.ink);
  }
  b.onclick = (e) => {
    e.stopPropagation();
    onSelect(issue.id);
  };
  host.append(b);
  return b;
}
function pos(b, x, y) {
  b.style.left = x + "px";
  b.style.top = y + "px";
}
export async function mount(host, m, file, issues, selected, onSelect, onPlace, get) {
  const selectedIssues = issues.filter(
    (s) => s.point?.model === file && s.mid === m.id && s.state !== "已撤回",
  );
  const a = m.assets;
  const source = (path) => "/assets/" + m.id + "/" + path.split("/").map(encodeURIComponent).join("/");
  let dispose = () => {},
    reset = () => {},
    focus = () => {},
    top = () => {},
    changing = false;
  host.replaceChildren();
  const loader = el("div", "loading", "加载空间数据…");
  host.append(loader);
  const marks = selectedIssues.map((s) => [mark(host, s, onSelect), s]);
  const highlight = (id) => {
    for (const [b, s] of marks) b.classList.toggle("selected", id === s.id);
  };
  highlight(selected);
  const valid = () => host.isConnected && loader.parentElement === host;
  try {
    if (file === "KML") {
      const layers = a.layers.filter((t) => t.coords.length),
        points = layers.flatMap((t) => t.coords);
      if (!points.length) throw Error("此 KML 只有模型引用或无可显示的坐标");
      let u = Infinity,
        v = -Infinity,
        l = Infinity,
        h = -Infinity;
      for (const [x, y] of points) {
        u = Math.min(u, x);
        v = Math.max(v, x);
        l = Math.min(l, y);
        h = Math.max(h, y);
      }
      const center = [(u + v) / 2, (l + h) / 2],
        ratio = Math.max(0.01, Math.cos((center[1] * Math.PI) / 180));
      const canvas = el("canvas", "map");
      host.append(canvas);
      const c = canvas.getContext("2d");
      let scale = 1,
        zoom = 1,
        cx,
        cy,
        dx = 0,
        dy = 0;
      const xy = ([x, y]) => [cx + (x - center[0]) * ratio * scale, cy - (y - center[1]) * scale];
      function draw() {
        const w = host.clientWidth,
          ht = host.clientHeight;
        if (!w || !ht) return;
        canvas.width = w * 2;
        canvas.height = ht * 2;
        c.scale(2, 2);
        cx = w / 2 + dx;
        cy = ht / 2 + dy;
        scale =
          Math.min(w / Math.max(0.0001, (v - u) * ratio), ht / Math.max(0.0001, h - l)) * 0.74 * zoom;
        c.font = "12px sans-serif";
        for (const feat of layers) {
          c.beginPath();
          feat.coords.forEach((p, i) => {
            const [x, y] = xy(p);
            i ? c.lineTo(x, y) : c.moveTo(x, y);
          });
          c.lineWidth = 2;
          c.strokeStyle = feat.kind === "LineString" ? "#e18c39" : "#197067";
          if (feat.kind === "Polygon") {
            c.closePath();
            c.fillStyle = "#39947225";
            c.fill();
          }
          c.stroke();
          const [x, y] = xy(feat.coords[0]);
          c.beginPath();
          c.arc(x, y, 4, 0, 7);
          c.fillStyle = "#1a6652";
          c.fill();
          c.fillText(feat.label, x + 8, y - 7);
        }
        for (const [b, s] of marks) pos(b, ...xy(s.point.xyz));
        c.fillText("经纬度示意   " + center.map((a) => a.toFixed(5)).join(" , "), 16, ht - 18);
      }
      canvas.onwheel = (e) => {
        e.preventDefault();
        zoom = Math.min(25, Math.max(0.25, zoom * (e.deltaY < 0 ? 1.15 : 0.87)));
        draw();
      };
      canvas.onpointermove = (e) => {
        if (e.buttons === 1 && !changing) {
          dx += e.movementX;
          dy += e.movementY;
          draw();
        }
      };
      canvas.onclick = (e) => {
        if (changing)
          onPlace(
            [center[0] + (e.offsetX - cx) / ratio / scale, center[1] - (e.offsetY - cy) / scale, 0],
            "经纬高",
          );
      };
      const ro = new ResizeObserver(draw);
      ro.observe(host);
      dispose = () => ro.disconnect();
      reset = top = () => {
        zoom = 1;
        dx = dy = 0;
        draw();
      };
      draw();
    } else if (file.toLowerCase().endsWith("tileset.json")) {
      if (!window.Cesium) {
        window.CESIUM_BASE_URL = "/static/cesium/";
        const css = document.createElement("link");
        css.rel = "stylesheet";
        css.href = window.CESIUM_BASE_URL + "Widgets/widgets.css";
        document.head.append(css);
        await new Promise((ok, no) => {
          const s = document.createElement("script");
          s.src = window.CESIUM_BASE_URL + "Cesium.js";
          s.onload = ok;
          s.onerror = () => no(Error("Cesium 加载失败"));
          document.head.append(s);
        });
      }
      if (!valid()) return;
      const C = window.Cesium,
        wrap = el("div", "ces");
      host.prepend(wrap);
      const viewer = new C.Viewer(wrap, {
        globe: false,
        baseLayer: false,
        animation: false,
        timeline: false,
        sceneModePicker: false,
        baseLayerPicker: false,
        geocoder: false,
        navigationHelpButton: false,
        infoBox: false,
        selectionIndicator: false,
        skyBox: false,
        skyAtmosphere: false,
        sun: false,
        moon: false,
        homeButton: false,
        fullscreenButton: false,
        requestRenderMode: true,
      });
      dispose = () => {
        if (!viewer.isDestroyed()) viewer.destroy();
      };
      viewer.scene.backgroundColor = C.Color.fromCssColorString("#dbe9e3");
      let tiles = await C.Cesium3DTileset.fromUrl(source(file));
      if (!valid()) {
        dispose();
        return;
      }
      viewer.scene.primitives.add(tiles);
      const frame = (pitch) =>
        viewer.zoomTo(tiles, new C.HeadingPitchRange(0, pitch, tiles.boundingSphere.radius * 3.5));
      reset = () => frame(-0.89);
      top = () => frame(-Math.PI / 2);
      const failure = tiles.tileFailed.addEventListener(() => {
        if (host.isConnected) host.title = "部分瓦片解析失败，请核对目录与格式";
      });
      viewer.scene.postRender.addEventListener(() => {
        for (const [b, s] of marks) {
          const p = C.SceneTransforms.worldToWindowCoordinates(
            viewer.scene,
            new C.Cartesian3(...s.point.xyz),
          );
          if (p) pos(b, p.x, p.y);
        }
      });
      viewer.screenSpaceEventHandler.setInputAction((e) => {
        if (!changing) return;
        const p = viewer.scene.pickPosition(e.position);
        if (p) onPlace([p.x, p.y, p.z], "人工选点");
      }, C.ScreenSpaceEventType.LEFT_CLICK);
      focus = (s) => {
        viewer.camera.flyToBoundingSphere(
          new C.BoundingSphere(
            new C.Cartesian3(...s.point.xyz),
            Math.max(2, tiles.boundingSphere.radius * 0.075),
          ),
          { duration: 0.7 },
        );
      };
      await reset();
    } else {
      const renderer = new T.WebGLRenderer({
        antialias: true,
        alpha: true,
        preserveDrawingBuffer: true,
      });
      renderer.setPixelRatio(Math.min(2, devicePixelRatio));
      renderer.outputColorSpace = T.SRGBColorSpace;
      const canvas = renderer.domElement;
      host.prepend(canvas);
      const scene = new T.Scene(),
        camera = new T.PerspectiveCamera(39, 1, 0.01, 10000);
      camera.up.set(0, 0, 1);
      const ctl = new OrbitControls(camera, canvas);
      ctl.screenSpacePanning = true;
      let obj,
        offset = new T.Vector3();
      const ext = file.split(".").pop().toLowerCase();
      dispose = () => {
        ctl.dispose();
        renderer.dispose();
        renderer.forceContextLoss();
        scene.traverse((n) => {
          n.geometry?.dispose();
          for (const mat of [n.material].flat())
            if (mat) {
              mat.map?.dispose();
              mat.dispose();
            }
        });
      };
      if (file.startsWith("geometry/")) {
        const r = await get("/api/m/" + m.id + "/points?path=" + encodeURIComponent(file));
        offset.fromArray(r.origin);
        const g = new T.BufferGeometry();
        g.setAttribute("position", new T.Float32BufferAttribute(r.xyz.flat(), 3));
        const colors = r.xyz.flatMap((v) =>
          new T.Color()
            .setHSL(
              0.5 - ((v[2] + r.origin[2] - r.low[2]) / Math.max(0.001, r.high[2] - r.low[2])) * 0.41,
              0.59,
              0.37,
            )
            .toArray(),
        );
        g.setAttribute("color", new T.Float32BufferAttribute(colors, 3));
        obj = new T.Points(
          g,
          new T.PointsMaterial({ vertexColors: true, size: 3, sizeAttenuation: false }),
        );
      } else if (ext === "obj") {
        const mgr = new T.LoadingManager(),
          loader = new OBJLoader(mgr);
        mgr.onLoad = () => {
          if (host.isConnected && obj) draw();
        };
        const mtl =
          a.textures.find((n) => n.toLowerCase() === file.slice(0, -3).toLowerCase() + "mtl") ||
          a.textures.find(
            (n) => n.slice(0, n.lastIndexOf("/")) === file.slice(0, file.lastIndexOf("/")),
          );
        if (mtl) {
          try {
            const mat = await new MTLLoader(mgr).loadAsync(source(mtl));
            mat.preload();
            loader.setMaterials(mat);
          } catch (err) {
            console.warn("纹理材料无法读取", err);
          }
        }
        obj = await loader.loadAsync(source(file));
      } else if (ext === "ply") {
        const geo = await new PLYLoader().loadAsync(source(file));
        if (geo.index) {
          geo.computeVertexNormals();
          obj = new T.Mesh(
            geo,
            new T.MeshStandardMaterial({
              vertexColors: !!geo.attributes.color,
              color: geo.attributes.color ? 0xffffff : 0x7faaa0,
            }),
          );
        } else
          obj = new T.Points(
            geo,
            new T.PointsMaterial({
              size: 2.5,
              sizeAttenuation: false,
              vertexColors: !!geo.attributes.color,
              color: geo.attributes.color ? 0xffffff : 0x26756a,
            }),
          );
      } else {
        obj = (await new GLTFLoader().loadAsync(source(file))).scene;
        obj.rotation.x = Math.PI / 2;
      }
      if (!valid()) {
        dispose();
        return;
      }
      obj.traverse((t) => {
        if (t.isMesh)
          for (const mat of [t.material].flat()) {
            mat.side = T.DoubleSide;
            if (mat.specular) mat.specular.set(0x030303);
          }
      });
      scene.add(obj);
      scene.add(new T.HemisphereLight(0xfffef0, 0xabbbb2, 1.83));
      const sun = new T.DirectionalLight(0xfff8ef, 1.85);
      sun.position.set(-37, -20, 58);
      scene.add(sun);
      const box = new T.Box3().setFromObject(obj),
        center = box.getCenter(new T.Vector3()),
        size = box.getSize(new T.Vector3());
      const r = Math.max(size.x, size.y, size.z, 0.1);
      if (!Number.isFinite(r) || box.isEmpty()) throw Error("网格为空或包含无效数值");
      camera.near = r / 10000;
      camera.far = r * 150;
      ctl.minDistance = r * 0.003;
      ctl.maxDistance = r * 12;
      reset = () => {
        ctl.target.copy(center);
        camera.position
          .copy(center)
          .add(
            new T.Vector3(0.2, -1.15, 1.39).multiplyScalar(
              r * Math.max(1, (1.05 * host.clientHeight) / host.clientWidth),
            ),
          );
        ctl.update();
      };
      top = () => {
        ctl.target.copy(center);
        camera.position.copy(center).add(new T.Vector3(0, -0.00001, 1.63).multiplyScalar(r));
        ctl.update();
      };
      focus = (s) => {
        const pt = new T.Vector3().fromArray(s.point.xyz).sub(offset);
        ctl.target.copy(pt);
        camera.position.copy(pt).add(new T.Vector3(0.02, -0.105, 0.32).multiplyScalar(r));
        ctl.update();
      };
      function draw() {
        if (!host.isConnected) return;
        renderer.render(scene, camera);
        const shown = [];
        for (const [b, s] of marks) {
          const q = new T.Vector3().fromArray(s.point.xyz).sub(offset).project(camera);
          b.hidden = Math.abs(q.z) > 1;
          const x = ((q.x + 1) * host.clientWidth) / 2,
            y = ((1 - q.y) * host.clientHeight) / 2;
          // 恰好落在另一标记附近时向下展开文字，保持点位不动。
          b.classList.toggle(
            "below",
            y < 42 || shown.some(([u, v]) => Math.abs(x - u) < 58 && y >= v && y - v < 47),
          );
          if (!b.hidden) shown.push([x, y]);
          pos(b, x, y);
        }
      }
      function resize() {
        if (!host.clientWidth || !host.clientHeight) return;
        camera.aspect = host.clientWidth / host.clientHeight;
        camera.updateProjectionMatrix();
        renderer.setSize(host.clientWidth, host.clientHeight);
        draw();
      }
      const ro = new ResizeObserver(resize);
      ro.observe(host);
      const old = dispose;
      dispose = () => {
        ro.disconnect();
        old();
      };
      ctl.addEventListener("change", draw);
      reset();
      resize();
      setTimeout(draw, 400);
      setTimeout(draw, 1700);
      canvas.onclick = (e) => {
        if (!changing) return;
        const ray = new T.Raycaster();
        ray.params.Points.threshold = r * 0.009;
        ray.setFromCamera(
          { x: (2 * e.offsetX) / host.clientWidth - 1, y: 1 - (2 * e.offsetY) / host.clientHeight },
          camera,
        );
        const hit = ray.intersectObject(obj, true)[0];
        if (!hit) return;
        const pt = hit.object.isPoints
          ? new T.Vector3()
              .fromBufferAttribute(hit.object.geometry.attributes.position, hit.index)
              .applyMatrix4(hit.object.matrixWorld)
          : hit.point;
        onPlace(pt.add(offset).toArray(), "人工选点");
      };
    }
    loader.remove();
    return {
      dispose,
      reset,
      top,
      focus: (s) => {
        highlight(s.id);
        if (s.mid === m.id && s.point?.model === file) focus(s);
      },
      highlight,
      place: (flag) => {
        changing = flag;
        host.classList.toggle("picking", flag);
      },
    };
  } catch (e) {
    dispose();
    if (host.isConnected) {
      host.replaceChildren(
        el("div", "loading", "无法打开模型。请检查资源、WebGL 和文件格式。 " + e.message),
      );
    }
    console.warn(e);
  }
}
