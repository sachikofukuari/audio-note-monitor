/**
 * Pixel-accurate port of nikdelvin/liquid-glass (SVG feDisplacementMap +
 * 3-channel RGB chromatic aberration + ResizeObserver backdrop-filter)
 * strictly targeting floating navigation/control layers (WWDC25 rules).
 */
(() => {
  const supportsBackdropFilterUrl = (() => {
    try {
      const el = document.createElement("div");
      el.style.cssText = "backdrop-filter: url(#test)";
      return (
        el.style.backdropFilter === "url(#test)" ||
        el.style.backdropFilter === 'url("#test")'
      );
    } catch {
      return false;
    }
  })();

  function getDisplacementMap({ height, width, radius, depth }) {
    const w = Math.max(24, Math.round(width));
    const h = Math.max(24, Math.round(height));
    const r = Math.max(0, Math.min(Math.min(w, h) / 2, radius));
    const d = Math.max(2, Math.min(Math.min(w, h) / 4, depth));
    const yStart = Math.ceil((r / h) * 15);
    const yEnd = Math.floor(100 - (r / h) * 15);
    const xStart = Math.ceil((r / w) * 15);
    const xEnd = Math.floor(100 - (r / w) * 15);

    return (
      "data:image/svg+xml;utf8," +
      encodeURIComponent(`<svg height="${h}" width="${w}" viewBox="0 0 ${w} ${h}" xmlns="http://www.w3.org/2000/svg">
  <style>.mix { mix-blend-mode: screen; }</style>
  <defs>
    <linearGradient id="Y" x1="0" x2="0" y1="${yStart}%" y2="${yEnd}%">
      <stop offset="0%" stop-color="#0F0" />
      <stop offset="100%" stop-color="#000" />
    </linearGradient>
    <linearGradient id="X" x1="${xStart}%" x2="${xEnd}%" y1="0" y2="0">
      <stop offset="0%" stop-color="#F00" />
      <stop offset="100%" stop-color="#000" />
    </linearGradient>
  </defs>
  <rect x="0" y="0" height="${h}" width="${w}" fill="#808080" />
  <g filter="blur(2px)">
    <rect x="0" y="0" height="${h}" width="${w}" fill="#000080" />
    <rect x="0" y="0" height="${h}" width="${w}" fill="url(#Y)" class="mix" />
    <rect x="0" y="0" height="${h}" width="${w}" fill="url(#X)" class="mix" />
    <rect x="${d}" y="${d}" height="${Math.max(4, h - 2 * d)}" width="${Math.max(4, w - 2 * d)}" fill="#808080" rx="${r}" ry="${r}" filter="blur(${d}px)" />
  </g>
</svg>`)
    );
  }

  function getDisplacementFilter({
    height,
    width,
    radius,
    depth,
    strength = 42,
    chromaticAberration = 2,
  }) {
    const w = Math.max(24, Math.round(width));
    const h = Math.max(24, Math.round(height));
    const mapHref = getDisplacementMap({ height: h, width: w, radius, depth });

    return (
      "data:image/svg+xml;utf8," +
      encodeURIComponent(`<svg height="${h}" width="${w}" viewBox="0 0 ${w} ${h}" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <filter id="displace" color-interpolation-filters="sRGB">
      <feImage x="0" y="0" height="${h}" width="${w}" href="${mapHref}" result="displacementMap" />
      <feDisplacementMap transform-origin="center" in="SourceGraphic" in2="displacementMap" scale="${strength + chromaticAberration * 2}" xChannelSelector="R" yChannelSelector="G" />
      <feColorMatrix type="matrix" values="1 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 1 0" result="displacedR" />
      <feDisplacementMap in="SourceGraphic" in2="displacementMap" scale="${strength + chromaticAberration}" xChannelSelector="R" yChannelSelector="G" />
      <feColorMatrix type="matrix" values="0 0 0 0 0  0 1 0 0 0  0 0 0 0 0  0 0 0 1 0" result="displacedG" />
      <feDisplacementMap in="SourceGraphic" in2="displacementMap" scale="${strength}" xChannelSelector="R" yChannelSelector="G" />
      <feColorMatrix type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 1 0 0  0 0 0 1 0" result="displacedB" />
      <feBlend in="displacedR" in2="displacedG" mode="screen" />
      <feBlend in2="displacedB" mode="screen" />
    </filter>
  </defs>
</svg>`) +
      "#displace"
    );
  }

  function redrawGlass(el) {
    if (!el || el.offsetParent === null) return;
    const rect = el.getBoundingClientRect();
    const width = Math.round(rect.width);
    const height = Math.round(rect.height);
    if (width < 12 || height < 12) return;

    const cs = getComputedStyle(el);
    const parsedR = parseFloat(cs.borderTopLeftRadius || "18");
    const radius = Math.min(Math.min(width, height) / 2, isNaN(parsedR) ? 18 : parsedR);
    const depth = parseFloat(el.dataset.lgDepth || "10");
    const strength = parseFloat(el.dataset.lgStrength || "40");
    const cab = parseFloat(el.dataset.lgCab || "2.5");
    const blur = parseFloat(el.dataset.lgBlur || "14");
    const brightness = parseFloat(el.dataset.lgBrightness || "1.10");
    const saturate = parseFloat(el.dataset.lgSaturate || "1.65");
    const cacheKey = `${width}x${height}x${radius.toFixed(1)}x${depth}x${strength}x${cab}x${blur}`;
    if (el.dataset.lgKey === cacheKey) return;
    el.dataset.lgKey = cacheKey;

    if (supportsBackdropFilterUrl) {
      const filterUrl = getDisplacementFilter({
        height,
        width,
        radius,
        depth,
        strength,
        chromaticAberration: cab,
      });
      const val = `blur(${blur * 0.45}px) url('${filterUrl}') blur(${blur}px) brightness(${brightness}) saturate(${saturate})`;
      el.style.backdropFilter = val;
      el.style.webkitBackdropFilter = val;
    } else {
      const fallback = `blur(${blur}px) brightness(${brightness}) saturate(${saturate})`;
      el.style.backdropFilter = fallback;
      el.style.webkitBackdropFilter = fallback;
    }
  }

  function attachAll() {
    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) {
        redrawGlass(entry.target);
      }
    });
    document.querySelectorAll(".lg-surface").forEach((el) => {
      redrawGlass(el);
      ro.observe(el);
    });
    window.ANM2LiquidGlass = { redrawGlass, supportsBackdropFilterUrl, getDisplacementMap, getDisplacementFilter };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", attachAll);
  } else {
    attachAll();
  }
})();
