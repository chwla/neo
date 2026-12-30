/**
 * The theme, in a form a canvas can use.
 *
 * The stylesheet's palette is two tiers: fifteen raw anchors, and about ninety
 * tokens `color-mix()`ed from them. Only the first tier is readable from here.
 * Custom properties resolve lazily, so `getPropertyValue("--neo-accent-a20")`
 * hands back the literal string "color-mix(in srgb, var(--neo-accent) 20%,
 * transparent)" rather than a colour -- useless to `fillStyle`. So this reads
 * the three anchors it needs as hex and does its own alpha arithmetic.
 *
 * Nothing here hard-codes white or black. Two themes make that a correctness
 * issue rather than a preference: Mono's accent is a near-white #e8e8e8, and
 * Paper is a light theme on #faf8f4, where an effect drawn to glow additively
 * over a dark ground disappears entirely.
 */

//: Everything the effects are allowed to draw with. Kept to three because each
//: one is an anchor every theme is already test-asserted to declare -- a
//: derived token would read back unresolved.
const ACCENT = "--neo-accent";
const BG = "--neo-bg";
const INK = "--neo-ink";

//: What the picker falls back to if the document has no computed style yet,
//: which is the case under `renderToStaticMarkup` in the tests.
const FALLBACK = { accent: [255, 45, 85], bg: [13, 5, 5], ink: [255, 233, 236] };

/**
 * `#abc` and `#aabbcc` both appear in the stylesheet -- Phosphor's ink
 * is written `#fff`. Anything else reads as null so the caller can fall back
 * rather than draw in NaN, which paints nothing and gives no clue why.
 */
export function parseHex(value) {
  const hex = String(value || "").trim().replace(/^#/, "");
  if (hex.length === 3) {
    const [r, g, b] = hex;
    const parsed = Number.parseInt(`${r}${r}${g}${g}${b}${b}`, 16);
    return Number.isNaN(parsed) ? null : [(parsed >> 16) & 255, (parsed >> 8) & 255, parsed & 255];
  }
  if (hex.length === 6) {
    const parsed = Number.parseInt(hex, 16);
    return Number.isNaN(parsed) ? null : [(parsed >> 16) & 255, (parsed >> 8) & 255, parsed & 255];
  }
  return null;
}

/** Relative luminance, sRGB. Used only to answer "is the ground light?". */
export function luminance([r, g, b]) {
  const channel = (raw) => {
    const c = raw / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
}

//: The words of a chat stand in the scene itself. How much ink the two kinds of
//: them are mixed with (steps 2 and 5 of the ramp in index.css, the dimmest a
//: chat uses), and the contrast each has to keep.
const WORDS = [[0.906, 7], [0.742, 4.5]];
//: How much of that room is used. The rest is for what one colour cannot know:
//: marks lying over each other, and a luminance the shaders only come close to.
const SPARE = 0.7;

/**
 * The luminance a scene may reach behind words: the most on a dark ground, the
 * least on a light one.
 */
export function lidFor({ ink, bg, isLight }) {
  const ground = luminance(bg);
  const limits = WORDS.map(([share, contrast]) => {
    const words = luminance(ink.map((channel, i) => channel * share + bg[i] * (1 - share))) + 0.05;
    return (isLight ? words * contrast : words / contrast) - 0.05;
  });
  const lid = isLight ? Math.max(...limits) : Math.min(...limits);
  return ground + (lid - ground) * SPARE;
}

/**
 * The palette for marks that words stand on: every colour keeps its hue and goes
 * no further from the ground than the lid. `amount` runs from 0, the scene by
 * itself, to 1. The shaders do the same to each pixel (`lay` in shader.js).
 */
export function quieten(palette, amount) {
  if (!amount) return palette;
  const ground = luminance(palette.bg);
  const room = Math.abs(lidFor(palette) - ground);
  const towards = (colour, share) => colour.map((channel, i) => palette.bg[i] + (channel - palette.bg[i]) * share);
  const quiet = (colour) => {
    const far = Math.abs(luminance(colour) - ground);
    const wanted = (room * far) / (far + room);
    let [share, step] = [0, 0.5];
    for (let i = 0; i < 12; i += 1, step /= 2) {
      if (Math.abs(luminance(towards(colour, share + step)) - ground) <= wanted) share += step;
    }
    return towards(colour, 1 - amount + amount * share).map(Math.round);
  };
  return { ...palette, accent: quiet(palette.accent), ink: quiet(palette.ink) };
}

export function rgba([r, g, b], alpha) {
  //: Clamped rather than trusted: intensity is a multiplier, so Vivid can push
  //: an effect's own alpha past 1, and a canvas given 1.4 silently draws
  //: nothing in some engines instead of drawing fully opaque.
  const a = Math.max(0, Math.min(1, alpha));
  return `rgba(${r}, ${g}, ${b}, ${a})`;
}

/**
 * A reusable `rgba()` string for one colour at a varying alpha.
 *
 * The effects assign `strokeStyle` and `fillStyle` from a freshly built string
 * per mark per frame -- two hundred and one of them a frame in Gradient, ninety
 * odd in Stars. Each one is a template literal assembled, handed to the context
 * and dropped, which is both an allocation and a colour parse for a value that
 * was almost certainly used a frame ago.
 *
 * Almost, because the alpha is driven by a sine and never lands on quite the
 * same float twice -- so a cache keyed on the exact number would grow without
 * bound and never hit. Keyed on thousandths it does both: the space is a
 * thousand entries wide, and every mark in a field lands on one of them.
 *
 * A thousandth is chosen to be invisible rather than merely small. Eight-bit
 * alpha resolves about one part in 255, so the error here is a fifth of the
 * smallest difference the display can show -- which is what makes this a cache
 * rather than a quantisation anyone could see. Coarser buckets would be cheaper
 * still and would show, as stepping in the twinkle.
 */
export function colourCache(colour) {
  const cache = new Map();
  return (alpha) => {
    const key = Math.round(Math.max(0, Math.min(1, alpha)) * 1000);
    let value = cache.get(key);
    if (value === undefined) {
      value = rgba(colour, key / 1000);
      cache.set(key, value);
    }
    return value;
  };
}

/**
 * Read the anchors off the document.
 *
 * Called once when an effect starts and again whenever `data-theme` changes,
 * which the engine watches for. Cheap enough at that rate -- it is three
 * property reads, not a per-frame cost.
 */
export function readPalette(root) {
  const element = root || (typeof document === "undefined" ? null : document.documentElement);
  let accent = null;
  let bg = null;
  let ink = null;

  if (element && typeof getComputedStyle === "function") {
    const style = getComputedStyle(element);
    accent = parseHex(style.getPropertyValue(ACCENT));
    bg = parseHex(style.getPropertyValue(BG));
    ink = parseHex(style.getPropertyValue(INK));
  }

  accent = accent || FALLBACK.accent;
  bg = bg || FALLBACK.bg;
  ink = ink || FALLBACK.ink;
  const isLight = luminance(bg) > 0.5;

  return {
    accent,
    bg,
    ink,
    isLight,
    rgba,
    //: Additive light is what makes a glow read on a dark ground, and it is
    //: also what makes one invisible on a light one, since screening toward
    //: white on near-white moves nothing. Effects that glow ask for this;
    //: effects that are better as flat shapes ignore it and draw source-over.
    glowMode: isLight ? "source-over" : "lighter",
  };
}
