// Color passes through a shaded core, a saturated body, and a narrow luminous rim.
const materials = {
  neutral:    {shadow: "#173c45", body: "#8cb8b1", rim: "#f0fff5", glow: .20, gloss: .58, density: .87, halo: .91},
  warm:       {shadow: "#6c263c", body: "#f38870", rim: "#ffe2aa", glow: .33, gloss: .44, density: .94, halo: 1.05},
  curious:    {shadow: "#07525d", body: "#2eddb8", rim: "#b8f9ff", glow: .28, gloss: .84, density: .79, halo: .99},
  focused:    {shadow: "#122b60", body: "#598ff1", rim: "#bcebff", glow: .15, gloss: 1.06, density: .98, halo: .89},
  wry:        {shadow: "#42165f", body: "#db54c9", rim: "#ffc5ee", glow: .26, gloss: .92, density: .78, halo: 1.03},
  pleased:    {shadow: "#105548", body: "#51d995", rim: "#ffe386", glow: .35, gloss: .66, density: .91, halo: 1.09},
  concerned:  {shadow: "#562822", body: "#ce673c", rim: "#f7b383", glow: .14, gloss: .53, density: .87, halo: .85},
  thoughtful: {shadow: "#222058", body: "#7d78da", rim: "#c9caff", glow: .25, gloss: .38, density: .72, halo: .97},
  awkward:    {shadow: "#5a2a40", body: "#e08aa6", rim: "#ffd6e2", glow: .18, gloss: .50, density: .84, halo: .92},
  unimpressed:{shadow: "#2c1d55", body: "#8c6fd6", rim: "#d6c8ff", glow: .12, gloss: .30, density: .80, halo: .88},
  deadpan:    {shadow: "#1b2b44", body: "#7f97b8", rim: "#d9e4f2", glow: .08, gloss: .40, density: .92, halo: .86},
  confirm:    {shadow: "#664829", body: "#e4ad5b", rim: "#ffe3a1", glow: .16, gloss: .48, density: .98, halo: .89},
  error:      {shadow: "#5d222f", body: "#e36465", rim: "#ffc0a9", glow: .18, gloss: .76, density: .88, halo: .88},
  offline:    {shadow: "#263137", body: "#677478", rim: "#a3adb0", glow: .04, gloss: .42, density: .72, halo: .86},
  idle:       {shadow: "#103d46", body: "#74beaa", rim: "#ceffe6", glow: .16, gloss: .64, density: .88, halo: .93},
};

// Posture, response to emphasis, and the direction of the light are independent of color.
const gestures = {
  neutral:    {width: 1,    tilt: 0,    lift: 0,     skew: 0,    sway: .025, pace: .78, relief: .91, key: -.06, spring: .70},
  warm:       {width: 1.09, tilt: -.13, lift: .07,   skew: .03,  sway: .040, pace: .72, relief: .89, key: -.25, spring: .78},
  curious:    {width: .93,  tilt: -.35, lift: .045,  skew: -.16, sway: .080, pace: 1.03, relief: 1.05, key: .22, spring: 1.05},
  focused:    {width: .94,  tilt: -.05, lift: 0,     skew: 0,    sway: .015, pace: .44, relief: .48, key: -.18, spring: .42},
  wry:        {width: 1.02, tilt: .33,  lift: .04,   skew: .22,  sway: .15,  pace: 1.19, relief: 1.20, key: .32, spring: 1.23},
  pleased:    {width: 1.06, tilt: -.12, lift: .10,   skew: .05,  sway: .10,  pace: 1.02, relief: 1.10, key: -.36, spring: 1.12},
  concerned:  {width: .87,  tilt: .16,  lift: -.085, skew: -.11, sway: .024, pace: .49, relief: .74, key: .18, spring: .47},
  thoughtful: {width: .97,  tilt: -.22, lift: -.015, skew: .10,  sway: .042, pace: .43, relief: 1.34, key: -.08, spring: .60},
  awkward:    {width: .92,  tilt: .10,  lift: -.03,  skew: -.08, sway: .060, pace: .62, relief: .80, key: .05,  spring: .55},
  unimpressed:{width: 1.08, tilt: .05,  lift: -.05,  skew: .04,  sway: .020, pace: .30, relief: .70, key: -.10, spring: .25},
  deadpan:    {width: .98,  tilt: 0,    lift: 0,     skew: 0,    sway: .004, pace: .18, relief: .60, key: -.05, spring: .10},
};

const phases = {
  ready:      {material: "idle",    speed: .34, fold: .09, stretch: 1,    presence: .88},
  connecting: {material: "focused", speed: .65, fold: .12, stretch: 1,    presence: .71},
  offline:    {material: "offline", speed: .12, fold: .04, stretch: .97,  presence: .65},
  listening:  {material: "idle",    speed: .47, fold: .10, stretch: 1.01, presence: .76},
  hearing:    {material: "curious", speed: 1,   fold: .16, stretch: 1.08, presence: .92},
  thinking:   {material: "thoughtful", speed: .90, fold: .15, stretch: .94, presence: .87},
  speaking:   {material: null,      speed: .97, fold: .16, stretch: 1.04, presence: 1},
  confirm:    {material: "confirm", speed: 0,   fold: .06, stretch: .98,  presence: .91},
  fault:      {material: "error",   speed: .30, fold: .08, stretch: .97,  presence: .86},
  error:      {material: "error",   speed: .29, fold: .07, stretch: .96,  presence: .86},
};

const colorKeys = ["shadow", "body", "rim"];
const LIGHT = document.documentElement.dataset.theme !== "dark";
const WHITE = [255, 255, 255];
const shapeKeys = ["speed", "fold", "stretch", "presence", "width", "tilt", "lift", "skew", "sway",
  "key", "spring", "glow", "gloss", "density", "halo", "accent"];
const mix = (a, b, f) => a + (b - a) * f;
const rgb = hex => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16));
const blend = (a, b, f) => a.map((v, i) => mix(v, b[i], f));
// Frame-rate independent smoothing: the same feel at 60 Hz and 120 Hz.
const approach = (value, goal, rate, dt) => value + (goal - value) * (1 - Math.exp(-rate * dt));
const easeInOut = f => f < .5 ? 4 * f * f * f : 1 - (-2 * f + 2) ** 3 / 2;

// The canvas is larger than the orb, so the glow fades to nothing before any canvas edge.
const SPREAD = 1.5;
const MORPH_MS = 520;

function pose(phase, expression, accent) {
  const base = phases[phase];
  const gesture = gestures[expression];
  const material = materials[base.material || expression];
  const result = {...gesture, ...base, ...material, accent,
    fold: base.fold * gesture.relief, speed: base.speed * gesture.pace};
  for (const key of colorKeys) {
    result[key] = rgb(material[key]);
    // The listening surface keeps a trace of the reply while returning to its quiet idle light.
    if (phase === "listening") result[key] = blend(result[key], rgb(materials[expression][key]), .32);
  }
  if (LIGHT) {
    // On white paper a bright rim disappears, so the light runs the other way: pale in shadow, deep at the highlight.
    const {shadow, body} = result;
    result.shadow = blend(body, WHITE, .15);
    result.body = blend(body, shadow, .5);
    result.rim = blend(shadow, [0, 0, 0], .25);
    result.glow *= .6;
  }
  return result;
}

// A latitude-longitude dot sphere. Seven floats per point: position, grain, and three wave phases.
function sphere(rows = 112, cols = 196) {
  const data = [], lines = [], rowsAt = [];
  for (let row = 0; row < rows; row++) {
    const lat = Math.PI * ((row + .5) / rows - .5);
    const y = Math.sin(lat), r = Math.cos(lat);
    const count = Math.max(8, Math.round(cols * r));
    const first = data.length / 7;
    rowsAt.push([first, count]);
    for (let col = 0; col < count; col++) {
      const lon = Math.PI * 2 * (col + (row % 2) / 2) / count;
      const x = r * Math.cos(lon), z = r * Math.sin(lon);
      data.push(x, y, z, ((col * 47 + row * 29) % 101) / 101, 2 * lon + 3 * y, 3 * lon - 4 * y, 2.7 * x + 3.7 * y - 2 * z);
      // Every other latitude carries a faint filament between neighbouring dots.
      if (row % 2 === 0 && col > 0) lines.push(first + col - 1, first + col);
    }
  }
  return {data: new Float32Array(data), lines: new Uint16Array(lines), count: data.length / 7, rowsAt};
}

const MESH_VERTEX = `#version 300 es
precision highp float;
layout(location = 0) in vec3 aBase;
layout(location = 1) in vec4 aWave;
uniform float uTime, uScale, uFold, uDpr, uSide, uLines, uLineAlpha;
uniform vec2 uView, uCenter, uSpin, uTilt;
uniform vec4 uShape, uLook;
uniform vec3 uShadow, uBody, uRim;
out vec4 vColor;
out float vDepth, vSize;
void main() {
  float x = aBase.x, y = aBase.y, z = aBase.z, t = uTime;
  float radius = 1. + uFold * sin(aWave.y + t * .64) + .05 * sin(aWave.z - t * .55);
  float bend = sin(aWave.w + t * .52);
  float xx = (x * uSpin.x + z * uSpin.y) * radius * uShape.x + uShape.y * (y * y - .28);
  float drape = .125 * sin(3.9 * x + 1.8 * y + .65 * t) * max(0., z);
  float yy = (y * radius + .12 * bend + drape) * uShape.z;
  float zz = (z * uSpin.x - x * uSpin.y) * radius;
  // Tilt the mesh twice so its latitude lines wrap visibly around the near and far edges.
  float height = yy * .92 - zz * .40;
  float depth = yy * .40 + zz * .92;
  vDepth = depth;
  // Far dots draw first and near dots over them, like a painter working back to front.
  if (uSide != 0. && (depth >= 0.) != (uSide > 0.)) { gl_Position = vec4(2., 2., 2., 1.); return; }
  vec2 screen = vec2(xx * uTilt.x - height * uTilt.y, xx * uTilt.y + height * uTilt.x) * uScale + uCenter;
  float key = uShape.w, gloss = uLook.x;
  float edge = max(0., 1. - abs(depth));
  float sheen = max(0., .5 + .5 * cos(aWave.w * 1.45 + t * .37));
  // A narrow grazing highlight crosses the upper fold, above the cool inner shadow.
  float crease = height + (.34 + key) * xx + .23 * cos(3. * xx + .28 * t) + .11 + key * .48 - uLook.z * .09;
  float highlight = exp(-(12. + 20. * gloss) * crease * crease) * max(0., depth);
  float light = .105 + .31 * edge + (.43 + .08 * gloss) * sheen * sheen
    + (.34 + .31 * gloss + .11 * uLook.z) * highlight + .25 * max(0., (-.68 + key) * xx - .76 * height);
  float shade = min(1., light * mix(.43, 1., smoothstep(-.26, -.1, depth)));
  vec3 color = shade < .71 ? mix(uShadow, uBody, shade / .71) : mix(uBody, uRim, (shade - .71) / .29);
  float alpha = (.23 + .77 * shade) * uLook.w;
  if (uLines > .5) {
    alpha *= uLineAlpha;
  } else {
    float coverage = clamp((uLook.y - aWave.x) * 5. + .52, .12, 1.);
    // A round dot with the same area as the square it replaces.
    float size = max(.38, uScale * (.0054 + .0076 * shade) * coverage) * 1.13 * uDpr;
    alpha *= min(1., size * size);
    vSize = max(size, 1.);
    gl_PointSize = vSize + 1.;
  }
  vColor = vec4(color * alpha, alpha);
  vec2 clip = screen / uView * 2. - 1.;
  gl_Position = vec4(clip.x, -clip.y, 0., 1.);
}`;

const MESH_FRAGMENT = `#version 300 es
precision highp float;
in vec4 vColor;
in float vDepth, vSize;
uniform float uLines;
out vec4 outColor;
void main() {
  if (uLines > .5) {
    if (vDepth <= -.1) discard;
    outColor = vColor;
    return;
  }
  // Antialiased disc: full inside, a one-pixel soft edge, nothing outside.
  float cover = clamp(vSize * .5 + .5 - length(gl_PointCoord - .5) * (vSize + 1.), 0., 1.);
  if (cover <= 0.) discard;
  outColor = vColor * cover;
}`;

const GLOW_VERTEX = `#version 300 es
void main() {
  vec2 corner = vec2(gl_VertexID == 1 ? 3. : -1., gl_VertexID == 2 ? 3. : -1.);
  gl_Position = vec4(corner, 0., 1.);
}`;

const GLOW_FRAGMENT = `#version 300 es
precision highp float;
uniform vec2 uCenter, uViewPx;
uniform float uDpr, uRadius, uStrength;
uniform vec3 uTint;
out vec4 outColor;
void main() {
  vec2 point = vec2(gl_FragCoord.x, uViewPx.y - gl_FragCoord.y) / uDpr;
  float d = min(1., distance(point, uCenter) / uRadius);
  // Reaches exactly zero with zero slope at the radius, so no edge or ring is ever visible.
  float falloff = (1. - d * d) * (1. - d * d) * (1. - smoothstep(.6, 1., d) * .35);
  // Dither by less than one 8-bit step to keep the dark gradient free of bands.
  float noise = fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(.06711056, .00583715)))) - .5;
  float alpha = max(0., uStrength * falloff + noise / 255. * min(1., falloff * 12.));
  outColor = vec4(uTint * alpha, alpha);
}`;

function compile(gl, vertex, fragment) {
  const program = gl.createProgram();
  for (const [type, source] of [[gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, fragment]]) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
    gl.attachShader(program, shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
  const uniforms = {};
  for (let i = 0; i < gl.getProgramParameter(program, gl.ACTIVE_UNIFORMS); i++) {
    const name = gl.getActiveUniform(program, i).name;
    uniforms[name] = gl.getUniformLocation(program, name);
  }
  return {program, uniforms};
}

// GPU renderer: the CPU only sends a few numbers per frame.
function gpuRenderer(canvas, mesh) {
  const gl = canvas.getContext("webgl2", {alpha: true, premultipliedAlpha: true, antialias: true});
  if (!gl) return null;
  let dots, glow, vao;
  function setup() {
    dots = compile(gl, MESH_VERTEX, MESH_FRAGMENT);
    glow = compile(gl, GLOW_VERTEX, GLOW_FRAGMENT);
    vao = gl.createVertexArray();
    gl.bindVertexArray(vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, mesh.data, gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 28, 0);
    gl.enableVertexAttribArray(1);
    gl.vertexAttribPointer(1, 4, gl.FLOAT, false, 28, 12);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, mesh.lines, gl.STATIC_DRAW);
    gl.bindVertexArray(null);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
  }
  try {
    setup();
  } catch (error) {
    console.warn("Orb falls back to 2D drawing:", error);
    gl.getExtension("WEBGL_lose_context")?.loseContext();
    return null;
  }
  let lost = false;
  canvas.addEventListener("webglcontextlost", event => { event.preventDefault(); lost = true; });
  canvas.addEventListener("webglcontextrestored", () => { setup(); lost = false; });
  return {
    draw(f) {
      if (lost) return;
      const {config: c} = f;
      gl.viewport(0, 0, canvas.width, canvas.height);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      const strength = c.glow * c.presence * .72;
      if (strength > .002) {
        const u = glow.uniforms;
        gl.useProgram(glow.program);
        gl.uniform2f(u.uCenter, f.box / 2, mix(f.box / 2, f.centerY, .5));
        gl.uniform2f(u.uViewPx, canvas.width, canvas.height);
        gl.uniform1f(u.uDpr, f.dpr);
        gl.uniform1f(u.uRadius, Math.min(f.box * .47, f.stage * .62 * c.halo));
        gl.uniform1f(u.uStrength, strength);
        gl.uniform3f(u.uTint, c.body[0] / 255, c.body[1] / 255, c.body[2] / 255);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
      }
      const u = dots.uniforms;
      gl.useProgram(dots.program);
      gl.bindVertexArray(vao);
      gl.uniform1f(u.uTime, f.time);
      gl.uniform1f(u.uScale, f.scale);
      gl.uniform1f(u.uFold, f.foldAmount);
      gl.uniform1f(u.uDpr, f.dpr);
      gl.uniform2f(u.uView, f.box, f.box);
      gl.uniform2f(u.uCenter, f.box / 2, f.centerY);
      gl.uniform2f(u.uSpin, Math.cos(f.spin), Math.sin(f.spin));
      gl.uniform2f(u.uTilt, Math.cos(f.tilt), Math.sin(f.tilt));
      gl.uniform4f(u.uShape, c.width, c.skew, c.stretch, c.key);
      gl.uniform4f(u.uLook, c.gloss, c.density, f.attack * f.stress, c.presence);
      for (const key of colorKeys) gl.uniform3f(u["u" + key[0].toUpperCase() + key.slice(1)], ...c[key].map(v => v / 255));
      // Filaments sit under the dots.
      const lineWidth = .38 + .22 * c.gloss;
      gl.uniform1f(u.uLines, 1);
      gl.uniform1f(u.uSide, 0);
      gl.uniform1f(u.uLineAlpha, (.34 + .23 * c.density) * Math.min(1, lineWidth * f.dpr));
      gl.drawElements(gl.LINES, mesh.lines.length, gl.UNSIGNED_SHORT, 0);
      gl.uniform1f(u.uLines, 0);
      gl.uniform1f(u.uSide, -1);
      gl.drawArrays(gl.POINTS, 0, mesh.count);
      gl.uniform1f(u.uSide, 1);
      gl.drawArrays(gl.POINTS, 0, mesh.count);
      gl.bindVertexArray(null);
    },
  };
}

// Fallback for browsers without WebGL 2: the same surface drawn with the 2D canvas.
function canvasRenderer(canvas, mesh) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  const levels = 28;
  let palette = [], paletteFor;
  return {
    maxFps: 30,
    draw(f) {
      const c = f.config;
      if (paletteFor !== c) {
        paletteFor = c;
        palette = Array.from({length: levels}, (_, index) => {
          const t = index / (levels - 1);
          const color = t < .71 ? blend(c.shadow, c.body, t / .71) : blend(c.body, c.rim, (t - .71) / .29);
          return `rgba(${color.map(Math.round).join(",")},${(.23 + .77 * t) * c.presence})`;
        });
      }
      const {box, scale, centerY, time} = f;
      ctx.setTransform(f.dpr, 0, 0, f.dpr, 0, 0);
      ctx.clearRect(0, 0, box, box);
      const glowY = mix(box / 2, centerY, .5);
      const radius = Math.min(box * .47, f.stage * .62 * c.halo);
      const haze = ctx.createRadialGradient(box / 2, glowY, 0, box / 2, glowY, radius);
      const tint = c.body.map(Math.round).join(",");
      const strength = c.glow * c.presence * .72;
      for (let i = 0; i <= 8; i++) {
        const d = i / 8;
        haze.addColorStop(d, `rgba(${tint},${strength * (1 - d * d) ** 2})`);
      }
      ctx.fillStyle = haze;
      ctx.fillRect(0, 0, box, box);
      const cs = Math.cos(f.spin), sn = Math.sin(f.spin), ct = Math.cos(f.tilt), st = Math.sin(f.tilt);
      const stressAttack = f.attack * f.stress;
      const bins = Array.from({length: levels}, () => new Path2D());
      const filaments = Array.from({length: levels}, () => new Path2D());
      const p = mesh.data;
      mesh.rowsAt.forEach(([first, count], row) => {
        let prevX, prevY;
        for (let i = first; i < first + count; i++) {
          const o = i * 7, x = p[o], y = p[o + 1], z = p[o + 2], bendPhase = p[o + 6];
          const radiusAt = 1 + f.foldAmount * Math.sin(p[o + 4] + time * .64) + .05 * Math.sin(p[o + 5] - time * .55);
          const bend = Math.sin(bendPhase + time * .52);
          const xx = (x * cs + z * sn) * radiusAt * c.width + c.skew * (y * y - .28);
          const drape = .125 * Math.sin(3.9 * x + 1.8 * y + .65 * time) * Math.max(0, z);
          const yy = (y * radiusAt + .12 * bend + drape) * c.stretch;
          const zz = (z * cs - x * sn) * radiusAt;
          const height = yy * .92 - zz * .40, depth = yy * .40 + zz * .92;
          const sx = (xx * ct - height * st) * scale + box / 2;
          const sy = (xx * st + height * ct) * scale + centerY;
          const edge = Math.max(0, 1 - Math.abs(depth));
          const sheen = Math.max(0, .5 + .5 * Math.cos(bendPhase * 1.45 + time * .37));
          const crease = height + (.34 + c.key) * xx + .23 * Math.cos(3 * xx + .28 * time) + .11 + c.key * .48 - stressAttack * .09;
          const highlight = Math.exp(-(12 + 20 * c.gloss) * crease * crease) * Math.max(0, depth);
          const light = .105 + .31 * edge + (.43 + .08 * c.gloss) * sheen ** 2
            + (.34 + .31 * c.gloss + .11 * stressAttack) * highlight + .25 * Math.max(0, (-.68 + c.key) * xx - .76 * height);
          const shade = Math.min(1, light * (depth < -.18 ? .43 : 1));
          const coverage = Math.max(.12, Math.min(1, (c.density - p[o + 3]) * 5 + .52));
          const dot = Math.max(.38, scale * (.0054 + .0076 * shade) * coverage);
          const bin = Math.round(shade * (levels - 1));
          bins[bin].rect(sx, sy, dot, dot);
          if (row % 2 === 0 && prevX !== undefined && depth > -.1) {
            filaments[bin].moveTo(prevX, prevY);
            filaments[bin].lineTo(sx, sy);
          }
          prevX = sx;
          prevY = sy;
        }
      });
      ctx.lineWidth = .38 + .22 * c.gloss;
      ctx.globalAlpha = .34 + .23 * c.density;
      filaments.forEach((path, i) => { ctx.strokeStyle = palette[i]; ctx.stroke(path); });
      ctx.globalAlpha = 1;
      bins.forEach((path, i) => { ctx.fillStyle = palette[i]; ctx.fill(path); });
    },
  };
}

export function createOrb(canvas, readLevel) {
  const mesh = sphere();
  let renderer = gpuRenderer(canvas, mesh);
  if (!renderer) {
    // A canvas that once held a WebGL context cannot give a 2D one, so draw on a fresh copy.
    const fresh = canvas.cloneNode();
    canvas.replaceWith(fresh);
    canvas = fresh;
    renderer = canvasRenderer(canvas, mesh);
  }
  if (!renderer) return () => {};
  canvas.dataset.renderer = renderer.maxFps ? "2d" : "webgl";
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  let phase = "connecting", expression = "neutral";
  let accent = .5, target = pose(phase, expression, accent), start = target, config = target;
  let changedAt = -Infinity, gestureAt = -Infinity, lastTurn;
  let energy = 0, attack = 0, slowEnergy = 0, live = 1, swell = 0, swellSpeed = 0;
  let frame = 0, last = 0, drawnAt = 0, time = 1.05, box = 0, dpr = 1, visible = false;

  function render(now) {
    if (!box) return;
    const dt = Math.min(.05, Math.max(0, (now - last) / 1000));
    last = now;
    if (config !== target) {
      const progress = motion.matches ? 1 : Math.min(1, Math.max(0, (now - changedAt) / MORPH_MS));
      const weight = easeInOut(progress);
      config = progress === 1 ? target : Object.fromEntries([
        ...colorKeys.map(key => [key, blend(start[key], target[key], weight)]),
        ...shapeKeys.map(key => [key, mix(start[key], target[key], weight)]),
      ]);
    }
    const still = motion.matches || phase === "confirm";
    const voice = still ? null : readLevel(phase);
    const level = voice?.level || 0;
    energy = approach(energy, level, level > energy ? 12 : 4.5, dt);
    slowEnergy = approach(slowEnergy, energy, 3.2, dt);
    const onset = still ? 0 : Math.min(1, 2 * Math.max(0, energy - slowEnergy) + (voice?.attack || 0));
    attack = approach(attack, onset, onset > attack ? 10 : 4.5, dt);
    live = approach(live, still ? 0 : 1, 5, dt);
    const release = Math.max(0, slowEnergy - energy);
    const beatAge = Math.max(0, (now - gestureAt) / 1000);
    const beat = !still && beatAge < 1 ? Math.sin(Math.PI * beatAge) * (1 - beatAge) : 0;
    const stress = config.spring * (.57 + .65 * config.accent);
    // The voice pushes the surface through a soft spring, so it swells and settles instead of jumping.
    const swellGoal = stress * (.026 * energy + .010 * attack - .014 * release) + .011 * beat;
    swellSpeed += ((swellGoal - swell) * 180 - swellSpeed * 14) * dt;
    swell += swellSpeed * dt;
    time += dt * config.speed;
    const stage = box / SPREAD;
    // A slow breath keeps the orb alive between words.
    const breath = live * .006 * Math.sin(now / 1000 * 1.7);
    const scale = stage * (.359 + swell + breath);
    const sway = config.sway * (Math.sin(time * 2.3) + energy * .65 + .52 * attack);
    renderer.draw({
      config, time, box, stage, dpr, scale, attack, stress,
      foldAmount: config.fold + stress * (.028 * energy + .013 * attack),
      spin: .3 + .22 * Math.sin(.38 * time),
      tilt: .428 + config.tilt * (1 + .32 * beat) + sway,
      centerY: box / 2 - (config.lift * (1 + .42 * beat + .37 * attack) + sway * .12 - release * .03) * scale,
    });
    drawnAt = now;
  }
  const animating = () => !motion.matches && (phase !== "confirm" || config !== target || Math.abs(swellSpeed) > 1e-4);
  function tick(now) {
    frame = 0;
    if (!renderer.maxFps || now - drawnAt >= 1000 / renderer.maxFps - 2) render(now);
    if (animating()) frame = requestAnimationFrame(tick);
  }
  function refresh() {
    cancelAnimationFrame(frame);
    frame = 0;
    if (!visible || document.hidden || !box) return;
    last = performance.now();
    render(last);
    if (animating()) frame = requestAnimationFrame(tick);
  }
  new ResizeObserver(([entry]) => {
    box = Math.min(entry.contentRect.width, entry.contentRect.height);
    dpr = Math.min(devicePixelRatio || 1, 2);
    canvas.width = canvas.height = Math.round(box * dpr);
    refresh();
  }).observe(canvas);
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    refresh();
  }).observe(canvas);
  motion.addEventListener("change", refresh);
  document.addEventListener("visibilitychange", refresh);
  return (next, feeling = "neutral", turn, emphasis = .5) => {
    if (Number.isInteger(turn) && turn !== lastTurn) {
      if (lastTurn !== undefined && turn > lastTurn) gestureAt = performance.now();
      lastTurn = turn;
    }
    const gesture = Object.hasOwn(gestures, feeling) ? feeling : "neutral";
    canvas.dataset.expression = gesture;
    const nextAccent = Number.isFinite(emphasis) ? Math.max(0, Math.min(1, emphasis)) : .5;
    if (phase === next && expression === gesture && accent === nextAccent) return;
    if (next === "speaking" && (expression !== gesture || accent !== nextAccent)) gestureAt = performance.now();
    start = config;
    changedAt = performance.now();
    phase = next;
    expression = gesture;
    accent = nextAccent;
    target = pose(phase, expression, accent);
    if (!frame) refresh();
  };
}
