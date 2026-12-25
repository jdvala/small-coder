import * as THREE from "https://esm.sh/three@0.170.0";

function initThreeHero() {
  const canvas = document.getElementById("hero-canvas");
  if (!canvas) return;
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
  } catch {
    return;
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(42, 1, 0.1, 100);
  camera.position.set(0, 0.35, 9.2);

  const root = new THREE.Group();
  root.position.set(2.15, 0.1, 0);
  scene.add(root);

  // Inner glowing brass core + outer wireframe geodesic shell
  const coreGeo = new THREE.IcosahedronGeometry(1.18, 1);
  const coreMat = new THREE.MeshStandardMaterial({
    color: 0xe5a93c,
    emissive: 0x6b430a,
    metalness: 0.72,
    roughness: 0.28,
    flatShading: true,
  });
  const coreMesh = new THREE.Mesh(coreGeo, coreMat);
  root.add(coreMesh);

  const cageGeo = new THREE.IcosahedronGeometry(1.62, 1);
  const cageMat = new THREE.MeshBasicMaterial({
    color: 0xf2efe9,
    wireframe: true,
    transparent: true,
    opacity: 0.24,
  });
  const cageMesh = new THREE.Mesh(cageGeo, cageMat);
  root.add(cageMesh);

  // Tilted orbital rings + 4 tool-invariant nodes
  const ringSpecs = [
    { radius: 2.65, tiltX: 0.55, tiltZ: 0.28, color: 0xe5a93c, speed: 0.45 },
    { radius: 3.15, tiltX: -0.68, tiltZ: -0.35, color: 0x3dd68c, speed: -0.34 },
  ];
  const satellites = [];
  const toolColors = [0xe5a93c, 0x3dd68c, 0x7aa2f7, 0xf2efe9];

  ringSpecs.forEach((spec, rIdx) => {
    const ringGeo = new THREE.TorusGeometry(spec.radius, 0.012, 12, 120);
    const ringMat = new THREE.MeshBasicMaterial({
      color: spec.color,
      transparent: true,
      opacity: 0.35,
    });
    const ringGroup = new THREE.Group();
    ringGroup.rotation.set(spec.tiltX, 0, spec.tiltZ);
    ringGroup.add(new THREE.Mesh(ringGeo, ringMat));
    root.add(ringGroup);

    for (let i = 0; i < 2; i += 1) {
      const idx = rIdx * 2 + i;
      const satGeo = new THREE.OctahedronGeometry(0.22, 0);
      const satMat = new THREE.MeshStandardMaterial({
        color: toolColors[idx],
        emissive: toolColors[idx],
        emissiveIntensity: 0.35,
        metalness: 0.5,
        roughness: 0.25,
      });
      const sat = new THREE.Mesh(satGeo, satMat);
      ringGroup.add(sat);
      satellites.push({
        mesh: sat,
        radius: spec.radius,
        angle: i * Math.PI + rIdx * 0.9,
        speed: spec.speed,
      });
    }
  });

  // Ambient depth particles
  const count = 240;
  const positions = new Float32Array(count * 3);
  for (let i = 0; i < count; i += 1) {
    positions[i * 3] = (Math.random() - 0.5) * 16;
    positions[i * 3 + 1] = (Math.random() - 0.5) * 10;
    positions[i * 3 + 2] = (Math.random() - 0.5) * 10;
  }
  const ptsGeo = new THREE.BufferGeometry();
  ptsGeo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  const ptsMat = new THREE.PointsMaterial({
    color: 0xf2efe9,
    size: 0.032,
    transparent: true,
    opacity: 0.45,
  });
  const stars = new THREE.Points(ptsGeo, ptsMat);
  scene.add(stars);

  const keyLight = new THREE.DirectionalLight(0xffe2a8, 2.2);
  keyLight.position.set(5, 6, 7);
  scene.add(keyLight);

  const rimLight = new THREE.DirectionalLight(0x3dd68c, 1.1);
  rimLight.position.set(-6, -4, 3);
  scene.add(rimLight);
  scene.add(new THREE.AmbientLight(0xffffff, 0.35));

  function resize() {
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(1, rect.width);
    const h = Math.max(1, rect.height);
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    root.position.x = w < 860 ? 0.2 : 2.15;
    root.scale.setScalar(w < 860 ? 0.78 : 1);
  }
  resize();
  window.addEventListener("resize", resize);

  let targetX = 0;
  let targetY = 0;
  let dragging = false;
  let lastPointer = { x: 0, y: 0 };
  let dragSpin = { x: 0, y: 0 };

  canvas.addEventListener("pointerdown", (e) => {
    dragging = true;
    lastPointer = { x: e.clientX, y: e.clientY };
  });
  window.addEventListener("pointerup", () => {
    dragging = false;
  });
  window.addEventListener("pointermove", (e) => {
    targetX = (e.clientX / window.innerWidth - 0.5) * 0.55;
    targetY = (e.clientY / window.innerHeight - 0.5) * 0.4;
    if (dragging) {
      dragSpin.y += (e.clientX - lastPointer.x) * 0.008;
      dragSpin.x += (e.clientY - lastPointer.y) * 0.008;
      lastPointer = { x: e.clientX, y: e.clientY };
    }
  });

  const clock = new THREE.Clock();
  function animate() {
    const t = clock.getElapsedTime();
    if (!reducedMotion) {
      coreMesh.rotation.y = t * 0.28 + dragSpin.y;
      coreMesh.rotation.x = t * 0.16 + dragSpin.x;
      cageMesh.rotation.y = -t * 0.18 + dragSpin.y * 0.8;
      cageMesh.rotation.z = t * 0.12;
      stars.rotation.y = t * 0.025;
      satellites.forEach((s) => {
        const a = s.angle + t * s.speed;
        s.mesh.position.set(Math.cos(a) * s.radius, Math.sin(a) * s.radius, 0);
        s.mesh.rotation.x = t * 1.1;
        s.mesh.rotation.y = t * 0.8;
      });
    }
    const scrollFrac = Math.min(1, window.scrollY / 700);
    camera.position.z = 9.2 - scrollFrac * 1.6;
    root.rotation.y += (targetX - root.rotation.y) * 0.05;
    root.rotation.x += (targetY - root.rotation.x) * 0.05;
    renderer.render(scene, camera);
    requestAnimationFrame(animate);
  }
  animate();
}

function initScrollProgressFallback() {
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

function initReveal() {
  const els = document.querySelectorAll(".reveal");
  if (!("IntersectionObserver" in window)) {
    els.forEach((el) => el.classList.add("is-visible"));
    return;
  }
  const io = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
          io.unobserve(entry.target);
        }
      });
    },
    { threshold: 0.1 }
  );
  els.forEach((el) => io.observe(el));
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

function initFeatureFilter() {
  let activeFilter = "all";
  const tabs = document.querySelectorAll(".tab-btn");
  const cards = document.querySelectorAll("#feature-cards .feature-card");
  const searchInput = document.getElementById("feature-search");

  function apply() {
    const query = (searchInput ? searchInput.value : "").trim().toLowerCase();
    cards.forEach((card) => {
      const cat = activeFilter === "all" || card.getAttribute("data-category") === activeFilter;
      const match = !query || card.textContent.toLowerCase().includes(query);
      card.hidden = !(cat && match);
    });
  }

  tabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      tabs.forEach((t) => t.classList.remove("is-active"));
      tab.classList.add("is-active");
      activeFilter = tab.getAttribute("data-filter") || "all";
      apply();
    });
  });
  if (searchInput) searchInput.addEventListener("input", apply);
}

function initCommandBuilder() {
  const bModel = document.getElementById("b-model");
  const bSandbox = document.getElementById("b-sandbox");
  const bMode = document.getElementById("b-mode");
  const bTheme = document.getElementById("b-theme");
  const bNoThink = document.getElementById("b-nothink");
  const bResume = document.getElementById("b-resume");
  const bDebug = document.getElementById("b-debug");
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
    if (bNoThink?.checked) parts.push("--no-thinking");
    if (bResume?.checked) parts.push("--resume");
    if (bDebug?.checked) parts.push("--debug");
    bOutput.textContent = parts.join(" ");
  }

  [bModel, bSandbox, bMode, bTheme, bNoThink, bResume, bDebug].forEach((el) => {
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

function initTuiSimulator() {
  const frame = document.getElementById("tui-preview");
  const stream = document.getElementById("tui-stream");
  const replayBtn = document.getElementById("replay-tui");

  document.querySelectorAll(".tui-theme-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (frame) frame.setAttribute("data-theme", btn.getAttribute("data-tui-theme") || "dark");
    });
  });

  if (replayBtn && stream) {
    replayBtn.addEventListener("click", () => {
      const items = Array.from(stream.children).slice(1);
      items.forEach((el) => {
        el.style.opacity = "0";
        el.style.transform = "translateY(6px)";
      });
      items.forEach((el, idx) => {
        setTimeout(() => {
          el.style.transition = "opacity 0.28s ease, transform 0.28s ease";
          el.style.opacity = "1";
          el.style.transform = "translateY(0)";
        }, idx * 240);
      });
    });
  }
}

initThreeHero();
initScrollProgressFallback();
initReveal();
wireDialog("shortcuts-dialog", "open-shortcuts", "close-shortcuts");
wireDialog("builder-dialog", "open-builder", "close-builder");
initCopyButtons();
initFeatureFilter();
initCommandBuilder();
initTuiSimulator();
