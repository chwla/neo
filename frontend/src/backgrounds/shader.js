/**
 * The part every shader background shares: compiling, uniforms, colours.
 *
 * A shader background is one fragment program over the whole field. The marks
 * canvas is the WebGL canvas itself rather than a copy of one, so the browser's
 * compositor does the stretching and a soft field can be drawn at a fraction of
 * the window's resolution for a fraction of the cost.
 *
 * Lifetime still belongs to `engine.js`. Nothing here owns a loop, an observer
 * or a timer; `ready()` is how the engine learns that a still frame has to wait
 * for the driver to finish compiling.
 */

import { lidFor, luminance } from "./palette.js";

const VERTEX = `
attribute vec2 aAt;
void main() { gl_Position = vec4(aAt, 0.0, 1.0); }`;

/**
 * What every fragment program starts with.
 *
 * `lay` is the one place that knows about light and dark grounds. On a dark one
 * colour is laid down as light. On Paper there is no light to add to near-white,
 * so the same brightness becomes how much pigment there is instead.
 *
 * With words in front (`uCalm`) a pixel goes no further from the ground than
 * `uLid`, the luminance they still read on. What is faint stays as it is, so the
 * scene keeps its shapes and only its highlights come down.
 *
 * Either way no channel ends up above the coverage. A canvas holds premultiplied
 * colour, where that is not a colour at all: Chrome and Firefox add it, Safari
 * turns the brightest edge of a black hole blue.
 */
const HEAD = `
#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
uniform vec2 uSize;
uniform float uTime, uGain, uDense, uLight, uPulse, uSeed, uPigment;
uniform vec3 uAccent, uWarm, uCool, uInk, uBg;
uniform float uCalm, uLid, uGround;

float hash(float n) { return fract(sin(n) * 43758.5453); }
float hash(vec2 p) {
  vec3 q = fract(vec3(p.xyx) * 0.1031);
  q += dot(q, q.yzx + 33.33);
  return fract((q.x + q.y) * q.z);
}
float noise(float x) {
  float i = floor(x), f = fract(x);
  f = f * f * (3.0 - 2.0 * f);
  return mix(hash(i), hash(i + 1.0), f);
}
float noise(vec2 p) {
  vec2 i = floor(p), f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), f.x),
             mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), f.x), f.y);
}
float fbm(vec2 p) {
  float sum = 0.0, amp = 0.5;
  for (int i = 0; i < 4; i++) {
    sum += amp * noise(p);
    p = mat2(1.6, 1.2, -1.2, 1.6) * p + 7.3;
    amp *= 0.5;
  }
  return sum;
}
// One layer of stars: at most one to a cell, twinkling at its own rate.
float stars(vec2 p, float cells, float size) {
  vec2 q = p * cells, id = floor(q), f = fract(q) - 0.5;
  float h = hash(id + uSeed);
  vec2 off = (vec2(hash(id + 17.1), hash(id + 41.7)) - 0.5) * 0.7;
  float d = length(f - off);
  float shine = step(0.72, h) * (0.35 + 0.65 * hash(id + 5.5));
  return shine * smoothstep(size, 0.0, d) * (0.6 + 0.4 * sin(uTime * (0.4 + h * 1.6) + h * 40.0));
}
vec4 behindWords(vec4 colour) {
  if (uCalm <= 0.0) return colour;
  vec3 seen = max(colour.rgb + uBg * (1.0 - colour.a), 0.0);
  float far = abs(dot(pow(seen, vec3(2.2)), vec3(0.2126, 0.7152, 0.0722)) - uGround);
  float room = abs(uLid - uGround);
  float share = far < 0.0005 ? 1.0 : room * (1.0 - exp(-far / room)) / far;
  if (uLight > 0.5) return colour * mix(1.0, share, uCalm);
  // White light brought down is grey. The more a pixel loses, the more it takes of the accent.
  float bright = max(colour.r, max(colour.g, colour.b));
  vec3 tint = uAccent / max(0.001, max(uAccent.r, max(uAccent.g, uAccent.b))) * bright;
  colour.rgb = mix(colour.rgb, tint, 0.45 * (1.0 - share) * uCalm);
  return colour * mix(1.0, pow(share, 0.4545), uCalm);
}
vec4 lay(vec3 light, float strength) {
  // Half a level of noise, so a slow gradient over near-black does not band.
  float grain = (hash(gl_FragCoord.xy + fract(uTime) * 61.0) - 0.5) / 255.0;
  strength *= uGain;
  float bright = max(light.r, max(light.g, light.b));
  if (uLight > 0.5) {
    float cover = 0.82 * (1.0 - exp(-bright * strength * 0.9));
    return behindWords(vec4(light / max(0.001, bright) * uPigment * cover, cover));
  }
  vec3 glow = clamp(1.0 - exp(-light * strength) + grain, 0.0, 1.0);
  return behindWords(vec4(glow, max(glow.r, max(glow.g, glow.b))));
}
`;

function toHsl([r, g, b]) {
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  const l = (max + min) / 2;
  const d = max - min;
  if (!d) return [0, 0, l];
  const s = d / (1 - Math.abs(2 * l - 1));
  let h;
  if (max === r) h = ((g - b) / d + 6) % 6;
  else if (max === g) h = (b - r) / d + 2;
  else h = (r - g) / d + 4;
  return [h * 60, s, l];
}

function toRgb([h, s, l]) {
  const c = (1 - Math.abs(2 * l - 1)) * s;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = l - c / 2;
  const [r, g, b] = h < 60 ? [c, x, 0] : h < 120 ? [x, c, 0] : h < 180 ? [0, c, x]
    : h < 240 ? [0, x, c] : h < 300 ? [x, 0, c] : [c, 0, x];
  return [r + m, g + m, b + m];
}

/** The accent with its hue turned. A grey accent has no hue, so Mono stays grey. */
export function turnHue(colour, degrees) {
  const [h, s, l] = toHsl(colour.map((channel) => channel / 255));
  return toRgb([(h + degrees + 360) % 360, s, l]);
}

/**
 * The accent, its two neighbours on the wheel, and the theme's ink and ground.
 *
 * The programs think in light: brighter means more. On a light ground every
 * colour is therefore handed over at full brightness, with the darkness it was
 * mixed at kept apart as `uPigment` for `lay` to put back. The ink becomes the
 * accent there, since the hottest spot of a drawing on paper is its deepest
 * colour and not its palest.
 */
export function colourFamily(palette, warm = 32, cool = -48) {
  const family = {
    uAccent: palette.accent.map((channel) => channel / 255),
    uWarm: turnHue(palette.accent, warm),
    uCool: turnHue(palette.accent, cool),
    uInk: palette.ink.map((channel) => channel / 255),
    uBg: palette.bg.map((channel) => channel / 255),
    uPigment: 1,
    uCalm: palette.calm || 0,
    uLid: lidFor(palette),
    uGround: luminance(palette.bg),
  };
  if (!palette.isLight) return family;
  const full = (colour) => colour.map((channel) => channel / Math.max(0.001, ...colour));
  return {
    ...family,
    uPigment: Math.max(...family.uAccent) * 0.92,
    uAccent: full(family.uAccent),
    uWarm: full(family.uWarm),
    uCool: full(family.uCool),
    uInk: full(family.uAccent),
  };
}

function compile(gl, type, source) {
  const shader = gl.createShader(type);
  gl.shaderSource(shader, source);
  gl.compileShader(shader);
  return shader;
}

/**
 * Compile and link without waiting for either.
 *
 * Asking a driver whether a program linked blocks until it has, and on Windows
 * that can be most of a second. Where the browser can answer "not yet", the
 * field stays empty for a few frames instead of the page freezing.
 */
export function createProgram(gl, vertex, fragment) {
  const parallel = gl.getExtension("KHR_parallel_shader_compile");
  const program = gl.createProgram();
  const shaders = [compile(gl, gl.VERTEX_SHADER, vertex), compile(gl, gl.FRAGMENT_SHADER, HEAD + fragment)];
  for (const shader of shaders) gl.attachShader(program, shader);
  gl.linkProgram(program);
  const places = new Map();
  let state = "pending";

  return {
    program,
    /** "pending", "ready" or "failed". */
    status() {
      if (state !== "pending") return state;
      if (parallel && !gl.getProgramParameter(program, parallel.COMPLETION_STATUS_KHR)) return state;
      state = gl.getProgramParameter(program, gl.LINK_STATUS) ? "ready" : "failed";
      if (state === "failed" && !gl.isContextLost()) {
        console.warn("Background shader:", ...shaders.map((shader) => gl.getShaderInfoLog(shader)));
      }
      return state;
    },
    uniform(name) {
      if (!places.has(name)) places.set(name, gl.getUniformLocation(program, name));
      return places.get(name);
    },
    destroy() {
      for (const shader of shaders) gl.deleteShader(shader);
      gl.deleteProgram(program);
    },
  };
}

export function setUniforms(gl, program, values) {
  for (const [name, value] of Object.entries(values)) {
    const at = program.uniform(name);
    if (at === null) continue;
    if (Array.isArray(value)) {
      if (value.length === 3) gl.uniform3fv(at, value);
      else gl.uniform2fv(at, value);
    } else {
      gl.uniform1f(at, value);
    }
  }
}

/** One triangle that covers the field: no seam down the diagonal, one vertex fewer. */
export function createCover(gl) {
  const buffer = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  return {
    draw(program) {
      const at = gl.getAttribLocation(program.program, "aAt");
      gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      gl.enableVertexAttribArray(at);
      gl.vertexAttribPointer(at, 2, gl.FLOAT, false, 0, 0);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    },
    destroy() { gl.deleteBuffer(buffer); },
  };
}

/**
 * A background that is one fragment program.
 *
 * `resolution` is how much of the window's own resolution the field needs; a
 * soft one looks the same at half. `fps` is a ceiling for one that moves too
 * slowly to need sixty. `warm` and `cool` turn the accent's hue for the two
 * companion colours. `start` is the moment the field opens on, chosen so that a
 * single still frame is already a good one.
 */
export function shaderBackground({ id, fragment, resolution = 0.5, fps = 60, warm, cool, start = 0 }) {
  return {
    id,
    surface: "webgl",
    resolution,
    fps,
    create({ gl, palette, intensity }) {
      const program = createProgram(gl, VERTEX, fragment);
      const cover = createCover(gl);
      const seed = Math.random() * 100;
      let colours = colourFamily(palette, warm, cool);
      let light = palette.isLight ? 1 : 0;
      let pulse = 0;

      return {
        ready: () => program.status() !== "pending",
        failed: () => program.status() === "failed",
        resize() {},
        retint(next) {
          colours = colourFamily(next, warm, cool);
          light = next.isLight ? 1 : 0;
        },
        pulse() { pulse = 1; },
        frame(_, dt, t) {
          if (program.status() !== "ready") return;
          pulse *= Math.exp(-dt * 1.4);
          gl.useProgram(program.program);
          setUniforms(gl, program, {
            ...colours,
            uSize: [gl.drawingBufferWidth, gl.drawingBufferHeight],
            uTime: t + start,
            uGain: intensity.alpha,
            uDense: intensity.density,
            uLight: light,
            uPulse: pulse,
            uSeed: seed,
          });
          cover.draw(program);
        },
        destroy() {
          cover.destroy();
          program.destroy();
        },
      };
    },
  };
}
