(async function run() {
  const appEl = document.getElementById("app");
  const statusEl = document.getElementById("status");
  const originalSvgNode = document.getElementById("stage");

  let alphaScale = 0;
  let isRunning = false;
  let elapsedBeforePauseMs = 0;
  let playStartMs = 0;
  let rafId = null;
  let renderFrame = () => {};

  function createStagePanel(title, svgNode) {
    const panelEl = document.createElement("div");
    panelEl.style.display = "grid";
    panelEl.style.gap = "6px";
    panelEl.style.justifyItems = "center";

    const titleEl = document.createElement("div");
    titleEl.textContent = title;
    titleEl.style.color = "#bbb";
    titleEl.style.fontSize = "12px";
    titleEl.style.letterSpacing = "0.04em";
    titleEl.style.textTransform = "uppercase";

    panelEl.append(titleEl, svgNode);
    return panelEl;
  }

  function createDifficultySlider({ id, min, max, value }) {
    const labelEl = document.createElement("label");
    labelEl.style.display = "inline-flex";
    labelEl.style.alignItems = "center";
    labelEl.style.gap = "6px";

    const textEl = document.createElement("span");
    textEl.textContent = "Difficulty";

    const inputEl = document.createElement("input");
    inputEl.id = id;
    inputEl.type = "range";
    inputEl.min = String(min);
    inputEl.max = String(max);
    inputEl.step = "1";
    inputEl.value = String(value);
    inputEl.style.width = "180px";

    const valueEl = document.createElement("span");
    valueEl.style.minWidth = "92px";
    valueEl.style.color = "#fff";

    labelEl.append(textEl, inputEl, valueEl);
    return { labelEl, inputEl, valueEl };
  }

  function getConfiguredOffsetLevels(config, variantName) {
    const variantConfig = config?.[variantName];
    const difficulties = variantConfig?.difficulty;
    const offsets = variantConfig?.offset;

    if (
      !Array.isArray(difficulties) ||
      !Array.isArray(offsets) ||
      difficulties.length === 0 ||
      difficulties.length !== offsets.length
    ) {
      throw new Error(`offset.config is missing valid ${variantName} difficulty/offset arrays.`);
    }

    const levels = difficulties
      .map((difficulty, index) => ({
        difficulty: Number(difficulty),
        offset: Number(offsets[index])
      }))
      .sort((a, b) => a.difficulty - b.difficulty);

    if (levels.some((level) => !Number.isFinite(level.difficulty) || !Number.isFinite(level.offset))) {
      throw new Error(`offset.config has non-numeric ${variantName} difficulty/offset values.`);
    }

    return levels;
  }

  function getOffsetForDifficulty(levels, difficulty) {
    if (difficulty <= levels[0].difficulty) {
      return levels[0].offset;
    }

    for (let i = 1; i < levels.length; i += 1) {
      const previous = levels[i - 1];
      const next = levels[i];

      if (difficulty <= next.difficulty) {
        const t = (difficulty - previous.difficulty) / (next.difficulty - previous.difficulty);
        return previous.offset + (next.offset - previous.offset) * t;
      }
    }

    return levels[levels.length - 1].offset;
  }

  function formatOffset(value) {
    return Number.isInteger(value) ? String(value) : value.toFixed(2).replace(/\.?0+$/, "");
  }

  function updateDifficultyReadout(valueEl, difficulty, offset) {
    valueEl.textContent = `${difficulty} (${formatOffset(offset)} px)`;
  }

  function createSeededRandom(seed) {
    let state = seed >>> 0;
    return () => {
      state = (state + 0x6d2b79f5) >>> 0;
      let t = state;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function createVectorFromPolar(length, angleRad) {
    return {
      x: length * Math.cos(angleRad),
      y: length * Math.sin(angleRad)
    };
  }

  function createLissajousTrajectories(pointCount) {
    const rng = createSeededRandom(0x5eed1234);
    const randomBetween = (min, max) => min + (max - min) * rng();

    return d3.range(pointCount).map(() => ({
      a: createVectorFromPolar(randomBetween(0.65, 1), randomBetween(0, Math.PI * 2)),
      b: createVectorFromPolar(randomBetween(0.25, 0.7), randomBetween(0, Math.PI * 2)),
      omega: randomBetween(1.35, 3.15),
      phi: randomBetween(0, Math.PI * 2),
      psi: randomBetween(0, Math.PI * 2)
    }));
  }

  function getLissajousOffset(trajectory, elapsedSeconds) {
    const primary = Math.sin(trajectory.omega * elapsedSeconds + trajectory.phi);
    const secondary = Math.sin(2 * trajectory.omega * elapsedSeconds + trajectory.psi);

    return {
      x: trajectory.a.x * primary + trajectory.b.x * secondary,
      y: trajectory.a.y * primary + trajectory.b.y * secondary
    };
  }

  function getCurrentElapsedMs(now = performance.now()) {
    if (!isRunning) {
      return elapsedBeforePauseMs;
    }
    return elapsedBeforePauseMs + (now - playStartMs);
  }

  function stopAnimationLoop() {
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
  }

  function tick(now) {
    if (!isRunning) {
      return;
    }
    renderFrame(getCurrentElapsedMs(now));
    rafId = requestAnimationFrame(tick);
  }

  try {
    if (!appEl || !statusEl || !originalSvgNode) {
      throw new Error("Missing required DOM nodes (#app, #stage, #status).");
    }

    const offsetConfig = await d3.json("./offset.config");
    const offsetLevels = getConfiguredOffsetLevels(offsetConfig, "lissajous");
    const minDifficulty = offsetLevels[0].difficulty;
    const maxDifficulty = offsetLevels[offsetLevels.length - 1].difficulty;
    alphaScale = getOffsetForDifficulty(offsetLevels, minDifficulty);

    const controlsEl = document.createElement("div");
    controlsEl.style.display = "flex";
    controlsEl.style.flexWrap = "wrap";
    controlsEl.style.alignItems = "center";
    controlsEl.style.justifyContent = "center";
    controlsEl.style.gap = "10px";
    controlsEl.style.color = "#ddd";
    controlsEl.style.fontSize = "13px";

    const {
      labelEl: difficultyLabelEl,
      inputEl: difficultyInputEl,
      valueEl: difficultyValueEl
    } = createDifficultySlider({
      id: "lissajous-difficulty",
      min: minDifficulty,
      max: maxDifficulty,
      value: minDifficulty
    });
    updateDifficultyReadout(difficultyValueEl, minDifficulty, alphaScale);

    const toggleButtonEl = document.createElement("button");
    toggleButtonEl.type = "button";
    toggleButtonEl.textContent = "Pause";
    toggleButtonEl.disabled = true;
    toggleButtonEl.style.padding = "5px 10px";
    toggleButtonEl.style.borderRadius = "4px";
    toggleButtonEl.style.border = "1px solid #444";
    toggleButtonEl.style.background = "#1b1b1b";
    toggleButtonEl.style.color = "#fff";
    toggleButtonEl.style.cursor = "pointer";

    controlsEl.append(difficultyLabelEl, toggleButtonEl);

    const stageRowEl = document.createElement("div");
    stageRowEl.style.display = "flex";
    stageRowEl.style.flexWrap = "wrap";
    stageRowEl.style.justifyContent = "center";
    stageRowEl.style.alignItems = "center";
    stageRowEl.style.gap = "16px";

    const variantSvgNode = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    variantSvgNode.id = "stage-lissajous";
    variantSvgNode.setAttribute("aria-label", "Walking man Lissajous point animation");

    const originalPanelEl = createStagePanel("Original", originalSvgNode);
    const variantPanelEl = createStagePanel("Lissajous", variantSvgNode);

    stageRowEl.append(originalPanelEl, variantPanelEl);

    appEl.insertBefore(controlsEl, statusEl);
    appEl.insertBefore(stageRowEl, statusEl);

    const originalSvg = d3.select(originalSvgNode);
    const variantSvg = d3.select(variantSvgNode);

    const data = await d3.json("./position.json");
    if (!data) {
      throw new Error("Could not load position.json");
    }

    const fps = Number(data.fps);
    const width = Number(data.width);
    const height = Number(data.height);
    const frameCount = Number(data.frame_count);
    const pointCount = Number(data.point_count);
    const tracks = data.tracks || [];
    const loop = data.loop || null;

    if (!fps || !width || !height || !frameCount || !pointCount || tracks.length !== pointCount) {
      throw new Error("position.json metadata is incomplete or invalid.");
    }

    const frames = Array.from({ length: frameCount }, () =>
      Array.from({ length: pointCount }, () => ({ x: 0, y: 0 }))
    );
    tracks.forEach((track) => {
      if (!Array.isArray(track.positions) || track.positions.length !== frameCount) {
        throw new Error(`Track ${track.id} has incomplete frame data.`);
      }
      const id = Number(track.id);
      (track.positions || []).forEach((pos) => {
        if (pos.frame >= 0 && pos.frame < frameCount && id >= 0 && id < pointCount) {
          frames[pos.frame][id] = { x: Number(pos.x), y: Number(pos.y) };
        }
      });
    });

    const badFrame = frames.findIndex((points) => points.some((p) => Number.isNaN(p.x) || Number.isNaN(p.y)));
    if (badFrame !== -1) {
      throw new Error(`Frame ${badFrame} has invalid point data.`);
    }

    originalSvg.attr("viewBox", `0 0 ${width} ${height}`).attr("width", width).attr("height", height);
    variantSvg.attr("viewBox", `0 0 ${width} ${height}`).attr("width", width).attr("height", height);

    const originalDots = originalSvg
      .selectAll("circle")
      .data(d3.range(pointCount), (d) => d)
      .join("circle")
      .attr("r", 2.4)
      .attr("fill", "#fff")
      .attr("cx", (id) => frames[0][id].x)
      .attr("cy", (id) => frames[0][id].y);

    const lissajousDots = variantSvg
      .selectAll("circle")
      .data(d3.range(pointCount), (d) => d)
      .join("circle")
      .attr("r", 2.4)
      .attr("fill", "#fff")
      .attr("cx", (id) => frames[0][id].x)
      .attr("cy", (id) => frames[0][id].y);

    const trajectories = createLissajousTrajectories(pointCount);
    const durationSeconds = frameCount / fps;
    if (loop) {
      statusEl.textContent = `Looping ${frameCount} frames (${durationSeconds.toFixed(2)}s) @ ${fps} fps, source start ${loop.start_frame}`;
    } else {
      statusEl.textContent = `Looping ${frameCount} frames (${durationSeconds.toFixed(2)}s) @ ${fps} fps`;
    }

    renderFrame = (elapsedMs) => {
      const elapsedSeconds = Math.max(0, elapsedMs) / 1000;
      const elapsedFrames = elapsedSeconds * fps;
      const current = ((elapsedFrames % frameCount) + frameCount) % frameCount;
      const a = Math.floor(current);
      const b = (a + 1) % frameCount;
      const frameAlpha = current - a;

      originalDots
        .attr("cx", (id) => {
          const p0 = frames[a][id];
          const p1 = frames[b][id];
          return p0.x + (p1.x - p0.x) * frameAlpha;
        })
        .attr("cy", (id) => {
          const p0 = frames[a][id];
          const p1 = frames[b][id];
          return p0.y + (p1.y - p0.y) * frameAlpha;
        });

      lissajousDots
        .attr("cx", (id) => {
          const p0 = frames[a][id];
          const p1 = frames[b][id];
          const baseX = p0.x + (p1.x - p0.x) * frameAlpha;
          const offset = getLissajousOffset(trajectories[id], elapsedSeconds);
          return baseX + alphaScale * offset.x;
        })
        .attr("cy", (id) => {
          const p0 = frames[a][id];
          const p1 = frames[b][id];
          const baseY = p0.y + (p1.y - p0.y) * frameAlpha;
          const offset = getLissajousOffset(trajectories[id], elapsedSeconds);
          return baseY + alphaScale * offset.y;
        });
    };

    difficultyInputEl.addEventListener("input", () => {
      const difficulty = Number(difficultyInputEl.value);
      alphaScale = getOffsetForDifficulty(offsetLevels, difficulty);
      updateDifficultyReadout(difficultyValueEl, difficulty, alphaScale);
      renderFrame(getCurrentElapsedMs());
    });

    toggleButtonEl.addEventListener("click", () => {
      if (isRunning) {
        elapsedBeforePauseMs = getCurrentElapsedMs();
        isRunning = false;
        stopAnimationLoop();
        toggleButtonEl.textContent = "Start";
        return;
      }

      isRunning = true;
      playStartMs = performance.now();
      toggleButtonEl.textContent = "Pause";
      rafId = requestAnimationFrame(tick);
    });

    renderFrame(0);
    isRunning = true;
    playStartMs = performance.now();
    toggleButtonEl.disabled = false;
    rafId = requestAnimationFrame(tick);
  } catch (error) {
    isRunning = false;
    stopAnimationLoop();
    console.error(error);
    if (statusEl) {
      statusEl.textContent = `Error: ${error.message}`;
    }
  }
})();
