/**
 * Petals on the wind.
 *
 * Each one tumbles on two axes at once, which is a scale in x and a scale in y
 * by the cosines of two angles that never quite agree. That is the whole
 * illusion: a flat shape sliding down the screen is confetti, and the same shape
 * passing through edge-on is a petal.
 *
 * They come off a branch that reaches in from the upper corner. It is grown once,
 * drawn once, and after that it is a single picture swaying by a degree.
 *
 * Three depths, drawn once each into small sprites. The nearest are drawn very
 * small and stretched, which blurs them the way something close to a lens is
 * blurred, on every browser and for nothing.
 */

const PETALS = 60;
const SPRITE = 64;

//: Share of the field, size on screen, speed, strength and sprite resolution.
const DEPTHS = [
  { share: 0.5, size: [13, 20], speed: 0.62, alpha: 0.55, detail: 0.5 },
  { share: 0.4, size: [25, 40], speed: 1, alpha: 0.95, detail: 1.5 },
  { share: 0.1, size: [88, 140], speed: 1.75, alpha: 0.4, detail: 0.14 },
];

const between = ([low, high]) => low + Math.random() * (high - low);

function petalPath(ctx, s) {
  ctx.beginPath();
  ctx.moveTo(0, s * 0.46);
  ctx.bezierCurveTo(-s * 0.42, s * 0.24, -s * 0.44, -s * 0.26, -s * 0.13, -s * 0.45);
  ctx.quadraticCurveTo(-s * 0.03, -s * 0.4, 0, -s * 0.31);
  ctx.quadraticCurveTo(s * 0.03, -s * 0.4, s * 0.13, -s * 0.45);
  ctx.bezierCurveTo(s * 0.44, -s * 0.26, s * 0.42, s * 0.24, 0, s * 0.46);
  ctx.closePath();
}

//: The picture the branch is drawn in, and where the corner of the window is in it.
const BRANCH = { width: 700, height: 470, corner: 40, detail: 1.5 };
//: A twig ends this far from the picture's edge: a flower and its stalk fit in
//: between, and none is cut off in a straight line.
const ROOM = 46;

/** Where a branch goes and what is on it, in its own space, from the corner. */
function growBranch() {
  const wood = [];
  const flowers = [];

  //: Not on top of one another. Two overlapping flowers are two flowers, six
  //: are a white smudge once the glow behind them is added.
  function bloom(flower) {
    if (flowers.every((one) => Math.hypot(one.x - flower.x, one.y - flower.y) > (one.size + flower.size) * 0.52)) {
      flowers.push(flower);
    }
  }

  function limb(x, y, angle, length, girth, depth) {
    const step = 17;
    const joints = Math.max(3, Math.round(length / step));
    let bend = (Math.random() - 0.5) * 0.05;
    for (let i = 0; i < joints; i += 1) {
      const u = i / joints;
      bend += (Math.random() - 0.5) * 0.07;
      bend *= 0.86;
      const turn = angle + bend + (Math.random() - 0.5) * 0.16;
      const [nx, ny] = [x + Math.cos(turn) * step, y + Math.sin(turn) * step];
      if (nx < BRANCH.corner + ROOM - BRANCH.width || ny > BRANCH.height - BRANCH.corner - ROOM) break;
      wood.push([x, y, nx, ny, Math.max(0.9, girth * (1 - 0.8 * u))]);
      angle += bend;
      [x, y] = [nx, ny];
      const side = Math.random() < 0.5 ? 1 : -1;
      if (depth < 2 && i > 1 && Math.random() < (depth ? 0.16 : 0.34)) {
        limb(x, y, angle + side * (0.45 + Math.random() * 0.55), length * (0.24 + Math.random() * 0.24), girth * 0.46, depth + 1);
      }
      if (u > (depth ? 0.25 : 0.2) && Math.random() < (depth ? 0.62 : 0.36)) {
        const off = 6 + Math.random() * 13;
        bloom({
          x: x + Math.cos(angle + side * 1.57) * off,
          y: y + Math.sin(angle + side * 1.57) * off,
          size: 13 + Math.random() * 17,
          angle: Math.random() * 6.28,
          flat: 0.62 + Math.random() * 0.38,
          alpha: 0.5 + Math.random() * 0.5,
        });
      }
    }
    bloom({ x, y, size: 11 + Math.random() * 9, angle: angle + 1.57, flat: 0.8, alpha: 0.8 });
  }

  limb(24, -26, 2.86, 560, 10, 0);
  limb(20, 60, 2.42, 330, 7, 0);
  return { wood, flowers };
}

export default {
  id: "petals",
  bloom: 2,

  create({ width, height, palette, intensity }) {
    let w = width;
    let h = height;
    let colours = palette;
    let sprites = null;
    let branch = null;
    let gust = 0;
    const grown = growBranch();
    const alpha = intensity.alpha;
    const count = Math.max(14, Math.round(PETALS * intensity.density));

    function spawn(petal, depth, above) {
      const from = DEPTHS[depth];
      return Object.assign(petal, {
        depth,
        size: between(from.size),
        x: Math.random() * (w * 1.35) - w * 0.35,
        y: above ? -Math.random() * h * 0.25 - 80 : Math.random() * h,
        fall: 21 + Math.random() * 17,
        drift: 20 + Math.random() * 18,
        roll: Math.random() * 6.28,
        rollRate: 0.6 + Math.random() * 1.1,
        pitch: Math.random() * 6.28,
        pitchRate: 0.4 + Math.random() * 0.8,
        angle: Math.random() * 6.28,
        turn: (Math.random() - 0.5) * 0.7,
        sway: Math.random() * 6.28,
      });
    }

    const petals = Array.from({ length: count }, (_, i) => {
      const u = i / count;
      return spawn({}, u < DEPTHS[0].share ? 0 : u < DEPTHS[0].share + DEPTHS[1].share ? 1 : 2, false);
    });

    function paintSprites() {
      const { accent, ink, isLight, rgba } = colours;
      const pale = accent.map((channel, i) => Math.round(channel + (ink[i] - channel) * (isLight ? 0 : 0.62)));
      sprites = DEPTHS.map(({ detail }) => {
        const sprite = document.createElement("canvas");
        sprite.width = sprite.height = Math.max(8, Math.round(SPRITE * detail));
        const ctx = sprite.getContext("2d");
        const s = sprite.width;
        ctx.translate(s / 2, s / 2);
        const blush = ctx.createLinearGradient(0, s * 0.46, 0, -s * 0.45);
        blush.addColorStop(0, rgba(accent, 0.95));
        blush.addColorStop(0.45, rgba(pale, isLight ? 0.6 : 0.7));
        blush.addColorStop(1, rgba(pale, isLight ? 0.5 : 0.85));
        ctx.fillStyle = blush;
        petalPath(ctx, s * 0.92);
        ctx.fill();
        if (detail >= 1) {
          ctx.strokeStyle = rgba(pale, 0.35);
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(0, s * 0.36);
          ctx.quadraticCurveTo(s * 0.03, 0, 0, -s * 0.2);
          ctx.stroke();
        }
        return sprite;
      });
    }

    function paintBranch() {
      const { accent, ink, bg, isLight, rgba } = colours;
      const blend = (a, b, k) => a.map((channel, i) => Math.round(channel + (b[i] - channel) * k));
      const picture = document.createElement("canvas");
      picture.width = BRANCH.width * BRANCH.detail;
      picture.height = BRANCH.height * BRANCH.detail;
      const ctx = picture.getContext("2d");
      ctx.scale(BRANCH.detail, BRANCH.detail);
      //: The corner is the branch's origin; it grows down and to the left.
      ctx.translate(BRANCH.width - BRANCH.corner, BRANCH.corner);
      ctx.lineCap = "round";
      ctx.strokeStyle = rgba(blend(accent, isLight ? ink : bg, isLight ? 0.45 : 0.42), 1);
      for (const [x, y, nx, ny, girth] of grown.wood) {
        ctx.lineWidth = girth;
        ctx.beginPath();
        ctx.moveTo(x, y);
        ctx.lineTo(nx, ny);
        ctx.stroke();
      }
      const heart = rgba(blend(accent, ink, isLight ? 0.35 : 0.85), 0.9);
      for (const flower of grown.flowers) {
        ctx.save();
        ctx.translate(flower.x, flower.y);
        ctx.rotate(flower.angle);
        ctx.scale(1, flower.flat);
        ctx.globalAlpha = flower.alpha;
        for (let i = 0; i < 5; i += 1) {
          ctx.save();
          ctx.rotate((i / 5) * Math.PI * 2);
          ctx.drawImage(sprites[1], -flower.size * 0.42, -flower.size * 0.86, flower.size * 0.84, flower.size * 0.92);
          ctx.restore();
        }
        ctx.fillStyle = heart;
        for (let i = 0; i < 6; i += 1) {
          const a = (i / 6) * 6.28 + 0.4;
          ctx.beginPath();
          ctx.arc(Math.cos(a) * flower.size * 0.17, Math.sin(a) * flower.size * 0.17, flower.size * 0.035 + 0.3, 0, 6.29);
          ctx.fill();
        }
        ctx.restore();
      }
      return picture;
    }

    return {
      resize(nextWidth, nextHeight) {
        const scaleX = nextWidth / (w || nextWidth);
        const scaleY = nextHeight / (h || nextHeight);
        for (const petal of petals) {
          petal.x *= scaleX;
          petal.y *= scaleY;
        }
        w = nextWidth;
        h = nextHeight;
      },
      retint(next) {
        colours = next;
        sprites = branch = null;
      },
      pulse() { gust = 1; },
      frame(ctx, dt, t) {
        if (!sprites) {
          paintSprites();
          branch = paintBranch();
        }
        gust *= Math.exp(-dt * 0.9);
        //: Wind is one thing for the whole field, and it breathes.
        const wind = 0.75 + 0.45 * Math.sin(t * 0.23) + 0.25 * Math.sin(t * 0.61 + 1.7) + gust * 5.5;
        const lift = (colours.isLight ? 1.15 : 0.9) * alpha;

        //: Two slow swings that disagree, and a shiver when the wind gets up.
        const reach = Math.max(0.55, Math.min(1.15, w / 1500));
        const swing = Math.sin(t * 0.31) * 0.011 + Math.sin(t * 0.83 + 1) * 0.005 + Math.sin(t * 7) * 0.012 * gust;
        ctx.save();
        ctx.translate(w, 0);
        ctx.rotate(swing - gust * 0.03);
        ctx.scale(reach, reach);
        ctx.globalAlpha = Math.min(1, 0.62 * lift);
        ctx.drawImage(branch, BRANCH.corner - BRANCH.width, -BRANCH.corner, BRANCH.width, BRANCH.height);
        ctx.restore();

        for (const petal of petals) {
          const { speed, alpha: strength } = DEPTHS[petal.depth];
          const flutter = Math.sin(t * 1.1 + petal.sway);
          petal.x += dt * speed * (petal.drift * wind + flutter * 13);
          petal.y += dt * speed * (petal.fall * (1 + 0.28 * flutter) - gust * 46);
          petal.roll += dt * petal.rollRate * (1 + gust * 3);
          petal.pitch += dt * petal.pitchRate * (1 + gust * 2);
          petal.angle += dt * petal.turn;
          if (petal.y > h + petal.size || petal.x > w + petal.size) {
            spawn(petal, petal.depth, Math.random() < 0.6);
            if (petal.y > 0) petal.x = -petal.size - Math.random() * 60;
            continue;
          }
          if (petal.x < -petal.size || petal.y < -petal.size) continue;

          const across = Math.cos(petal.roll);
          const down = 0.42 + 0.58 * Math.abs(Math.cos(petal.pitch));
          ctx.save();
          ctx.translate(petal.x, petal.y);
          ctx.rotate(petal.angle);
          ctx.scale(Math.abs(across) < 0.06 ? 0.06 : across, down);
          //: Edge-on it catches the light, which is what makes a tumble flash.
          ctx.globalAlpha = Math.min(1, strength * lift * (0.68 + 0.32 * (1 - Math.abs(across))));
          ctx.drawImage(sprites[petal.depth], -petal.size / 2, -petal.size / 2, petal.size, petal.size);
          ctx.restore();
        }
        ctx.globalAlpha = 1;
      },
    };
  },
};
