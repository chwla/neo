const ENDS_LIKE_A_PICTURE = /\.(png|jpe?g|gif|webp|bmp|tiff?|hei[cf]|avif)$/i;

/**
 * Whether a chosen file is a picture for the gallery. Not every system tells the browser what an
 * iPhone's picture is, so its name counts too. A drawing (SVG) is text, and is read as that.
 */
export function isPicture({ type = "", name = "" }) {
  if (type.startsWith("image/svg")) return false;
  return type.startsWith("image/") || ENDS_LIKE_A_PICTURE.test(name);
}
