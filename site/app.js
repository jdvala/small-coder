import * as THREE from "https://esm.sh/three@0.170.0";
import { RoomEnvironment } from "https://esm.sh/three@0.170.0/examples/jsm/environments/RoomEnvironment.js";
import { animate, inView, scroll, spring, stagger } from "https://esm.sh/motion@12.0.0";

function initHarness3D() {
  const canvas = document.getElementById("scene-canvas");
  if (!canvas) return;
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
  } catch {
    return;
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.15;

  const scene = new THREE.Scene();
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;

  const camera = new THREE.PerspectiveCamera(36, 1, 0.1, 100);
  camera.position.set(0, 0.15, 8.2);

  const rig = new THREE.Group();
  rig.position.set(1.75, 0, 0);
  scene.add(rig);

  // Inner kinetic torus-knot core + sleek glass shell
  const knotGeo = new THREE.TorusKnotGeometry(0.92, 0.24, 180, 32, 2, 3);
  const knotMat = new THREE.MeshStandardMaterial({
    color: 0xff6b35,
    emissive: 0x3b1204,
    metalness: 0.85,
    roughness: 0.18,
  });
  const knotMesh = new THREE.Mesh(knotGeo, knotMat);
  rig.add(knotMesh);

  const glassShell = new THREE.Mesh(
    new THREE.SphereGeometry(1.52, 48, 48),
    new THREE.MeshPhysicalMaterial({
      color: 0xffffff,
      transparent: true,
      opacity: 0.14,
      roughness: 0.06,
      metalness: 0.05,
      clearcoat: 1.0,
      clearcoatRoughness: 0.05,
      ior: 1.45,
    })
  );
  rig.add(glassShell);

  // 4 Precision Gyroscopic Gimbal Rings (representing the 4 strict tools)
  const ringConfigs = [
    { radius: 2.05, tube: 0.022, tilt: [0.45, 0.2, 0.1], speed: [0.32, 0.18, 0] },
    { radius: 2.38, tube: 0.022, tilt: [-0.55, 0.35, 0.4], speed: [-0.22, 0.3, 0.1] },
    { radius: 2.72, tube: 0.022, tilt: [0.25, -0.5, -0.35], speed: [0.18, -0.26, 0.15] },
    { radius: 3.06, tube: 0.022, tilt: [-0.35, -0.2, 0.6], speed: [-0.14, -0.18, -0.2] },
  ];

  const rings = [];
  ringConfigs.forEach((cfg, idx) => {
    const mat = new THREE.MeshStandardMaterial({
      color: idx === 2 ? 0xff6b35 : 0xc8c8d2,
      emissive: idx === 2 ? 0x6b2208 : 0x000000,
      metalness: 0.88,
      roughness: 0.16,
    });
    const ring = new THREE.Mesh(new THREE.TorusGeometry(cfg.radius, cfg.tube, 20, 140), mat);
    ring.rotation.set(...cfg.tilt);

    const node = new THREE.Mesh(
      new THREE.SphereGeometry(0.075, 20, 20),
      new THREE.MeshStandardMaterial({
        color: idx === 2 ? 0xff6b35 : 0x34d399,
        emissive: idx === 2 ? 0xff6b35 : 0x34d399,
        emissiveIntensity: 0.9,
      })
    );
    node.position.x = cfg.radius;
    ring.add(node);

    rig.add(ring);
    rings.push({ mesh: ring, mat, cfg });
  });

  // Subtle ambient starfield
  const count = 180;
  const positions = new Float32Array(count * 3);
  for (let i = 0; i < count; i += 1) {
    positions[i * 3] = (Math.random() - 0.5) * 16;
    positions[i * 3 + 1] = (Math.random() - 0.5) * 10;
    positions[i * 3 + 2] = (Math.random() - 0.5) * 10;
  }
  const ptsGeo = new THREE.BufferGeometry();
  ptsGeo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  const stars = new THREE.Points(
    ptsGeo,
    new THREE.PointsMaterial({ color: 0x9898a6, size: 0.028, transparent: true, opacity: 0.45 })
  );
  scene.add(stars);

  const keyLight = new THREE.DirectionalLight(0xfff1e0, 2.2);
  keyLight.position.set(5, 6, 6);
  scene.add(keyLight);

  const rimLight = new THREE.DirectionalLight(0x34d399, 1.0);
  rimLight.position.set(-6, -4, 3);
  scene.add(rimLight);

  function resize() {
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(1, rect.width);
    const h = Math.max(1, rect.height);
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    rig.position.x = w < 900 ? 0.1 : 1.75;
    rig.scale.setScalar(w < 900 ? 0.72 : 1);
  }
  resize();
  window.addEventListener("resize", resize);

  let activeTool = 2;
  const toolButtons = document.querySelectorAll(".tool-key");
  function selectTool(index) {
    activeTool = index;
    toolButtons.forEach((b, idx) => b.classList.toggle("is-pressed", idx === index));
    rings.forEach((r, idx) => {
      const active = idx === index;
      r.mat.color.setHex(active ? 0xff6b35 : 0xc8c8d2);
      r.mat.emissive.setHex(active ? 0x6b2208 : 0x000000);
    });
  }
  toolButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      if (!reducedMotion) {
        animate(
          btn,
          { scale: [1, 0.97, 1] },
          { type: spring, stiffness: 480, damping: 24 }
        );
      }
      selectTool(Number(btn.getAttribute("data-tool-index") || 0));
    });
  });
  selectTool(2);

  let dragging = false;
  let lastX = 0;
  let lastY = 0;
  let rotY = 0;
  let rotX = 0;
  let mouseX = 0;
  let mouseY = 0;

  canvas.addEventListener("pointerdown", (e) => {
    dragging = true;
    lastX = e.clientX;
    lastY = e.clientY;
  });
  window.addEventListener("pointerup", () => {
    dragging = false;
  });
  window.addEventListener("pointermove", (e) => {
    mouseX = (e.clientX / window.innerWidth - 0.5) * 0.45;
    mouseY = (e.clientY / window.innerHeight - 0.5) * 0.35;
    if (!dragging) return;
    rotY += (e.clientX - lastX) * 0.008;
    rotX = Math.max(-0.6, Math.min(0.6, rotX + (e.clientY - lastY) * 0.006));
    lastX = e.clientX;
    lastY = e.clientY;
  });

  const clock = new THREE.Clock();
  function animateScene() {
    const dt = Math.min(0.05, clock.getDelta());
    if (!reducedMotion) {
      knotMesh.rotation.y += dt * 0.35;
      knotMesh.rotation.x += dt * 0.18;
      stars.rotation.y += dt * 0.02;
      rings.forEach((r, idx) => {
        const boost = idx === activeTool ? 2.1 : 1.0;
        r.mesh.rotation.x += dt * r.cfg.speed[0] * boost;
        r.mesh.rotation.y += dt * r.cfg.speed[1] * boost;
        r.mesh.rotation.z += dt * r.cfg.speed[2] * boost;
      });
    }

    rig.rotation.y += (rotY + mouseX - rig.rotation.y) * 0.06;
    rig.rotation.x += (rotX + mouseY - rig.rotation.x) * 0.06;
    renderer.render(scene, camera);
    requestAnimationFrame(animateScene);
  }
  animateScene();
}

function initMotionChoreography() {
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

  const heroItems = document.querySelectorAll(
    ".hero-kicker, .hero h1, .hero-copy, .cmd-strip, .hero-buttons"
  );
  if (heroItems.length) {
    animate(
      heroItems,
      { opacity: [0, 1], y: [20, 0] },
      { duration: 0.55, delay: stagger(0.07), ease: [0.22, 1, 0.36, 1] }
    );
  }

  const pageHeroItems = document.querySelectorAll(".page-hero > *");
  if (pageHeroItems.length) {
    animate(
      pageHeroItems,
      { opacity: [0, 1], y: [14, 0] },
      { duration: 0.45, delay: stagger(0.06), ease: [0.22, 1, 0.36, 1] }
    );
  }

  const hud = document.querySelector(".stage-hud");
  if (hud) {
    scroll(animate(hud, { opacity: [1, 0.2] }), {
      target: document.querySelector(".hero") || undefined,
      offset: ["start start", "end start"],
    });
  }

  document.querySelectorAll(".tool-key, .doc-card").forEach((card) => {
    card.addEventListener("pointermove", (e) => {
      const rect = card.getBoundingClientRect();
      card.style.setProperty("--mx", `${e.clientX - rect.left}px`);
      card.style.setProperty("--my", `${e.clientY - rect.top}px`);
    });
  });

  inView(
    ".switch-grid, .doc-grid, .spec-section",
    (info) => {
      const target = info.target || info;
      const children = target.querySelectorAll(
        ".tool-key, .doc-card, .spec-aside, tbody tr, details"
      );
      const els = children.length ? children : [target];
      animate(
        els,
        { opacity: [0, 1], y: [14, 0] },
        { duration: 0.45, delay: stagger(0.045), ease: [0.22, 1, 0.36, 1] }
      );
    },
    { amount: 0.12 }
  );
}

function initScrollFallback() {
  if (CSS.supports("animation-timeline", "scroll()")) return;
  const bar = document.getElementById("scroll-progress");
  if (!bar) return;
  const update = () => {
    const max = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
    bar.style.transform = `scaleX(${Math.min(1, window.scrollY / max)})`;
  };
  window.addEventListener("scroll", update, { passive: true });
  update();
}

function wireDialog(dialogId, openId, closeId) {
  const dialog = document.getElementById(dialogId);
  const openBtn = document.getElementById(openId);
  const closeBtn = document.getElementById(closeId);
  if (!dialog || !openBtn || !closeBtn) return;
  openBtn.addEventListener("click", () => dialog.showModal());
  closeBtn.addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (e) => {
    if (e.target === dialog) dialog.close();
  });
}

function initCopyButtons() {
  document.querySelectorAll(".copy-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const text = btn.getAttribute("data-copy") || "";
      try {
        await navigator.clipboard.writeText(text);
        const prev = btn.textContent;
        btn.textContent = "Copied";
        setTimeout(() => {
          btn.textContent = prev;
        }, 1400);
      } catch {
        btn.textContent = "Copy";
      }
    });
  });
}

function initBuilder() {
  const bModel = document.getElementById("b-model");
  const bSandbox = document.getElementById("b-sandbox");
  const bMode = document.getElementById("b-mode");
  const bTheme = document.getElementById("b-theme");
  const bOutput = document.getElementById("b-output");
  const bCopy = document.getElementById("b-copy");

  function update() {
    if (!bOutput) return;
    const parts = ["uv run small-coder"];
    if (bModel?.value) parts.push(`--model ${bModel.value}`);
    if (bSandbox?.value) parts.push(`--sandbox ${bSandbox.value}`);
    if (bMode?.value) {
      parts.push(bMode.value === "yolo" ? "--no-permission" : `--mode ${bMode.value}`);
    }
    if (bTheme?.value) parts.push(`--theme ${bTheme.value}`);
    bOutput.textContent = parts.join(" ");
  }

  [bModel, bSandbox, bMode, bTheme].forEach((el) => {
    if (el) el.addEventListener("change", update);
  });
  if (bCopy && bOutput) {
    bCopy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(bOutput.textContent || "");
        bCopy.textContent = "Copied";
        setTimeout(() => {
          bCopy.textContent = "Copy Command";
        }, 1400);
      } catch {
        bCopy.textContent = "Copy Command";
      }
    });
  }
}

initHarness3D();
initMotionChoreography();
initScrollFallback();
wireDialog("shortcuts-dialog", "open-shortcuts", "close-shortcuts");
wireDialog("builder-dialog", "open-builder", "close-builder");
initCopyButtons();
initBuilder();
