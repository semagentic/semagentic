/* Installed in the sandboxed map frame. All tile reads go through its private port. */
"use strict";

function showMap(port, data) {
  const map = L.map("map", { attributionControl: false, minZoom: 1, maxZoom: 23 });
  let style = data.baseStyle === "standard-satellite" ? "satellite" : "streets";
  const pending = new Map();
  const queue = [];
  // A small cache belongs to this open frame and is discarded on close.
  const images = new Map();
  let bytes = 0;
  let serial = 0;

  function assign({ image, done }, src) {
    image.onload = () => done(null, image);
    image.onerror = () => done(new Error("Invalid tile"), image);
    image.src = src;
  }
  function dispatch() {
    while (pending.size < 3 && queue.length) {
      const job = queue.shift();
      if (job.cancelled) continue;
      if (images.has(job.tile)) {
        assign(job, images.get(job.tile));
        continue;
      }
      pending.set(job.id, job);
      port.postMessage({ id: job.id, tile: job.tile });
    }
  }
  const Tiles = L.GridLayer.extend({
    createTile(coords, done) {
      const image = document.createElement("img");
      image.alt = "";
      const tile = [style, coords.z - 1, coords.x, coords.y].join("/");
      const job = image.job = { image, done, tile, id: ++serial };
      queue.push(job);
      dispatch();
      return image;
    },
  });
  const tiles = new Tiles({ tileSize: 512, updateWhenIdle: true, keepBuffer: 1 });
  tiles.on("tileunload", ({ tile }) => { tile.job.cancelled = true; });
  tiles.addTo(map);

  const overlays = L.featureGroup().addTo(map);
  function label(text) {
    const node = document.createElement("span");
    node.textContent = text;
    return node;
  }
  const color = (value, fallback) => /^#[a-f0-9]{3,8}$/i.test(value) ? value : fallback;
  for (const layer of data.layers) {
    const paint = layer.paint || {};
    const options = {
      color: color(paint["line-color"] || paint["fill-color"], "#2265d8"),
      weight: Math.min(14, Math.max(1, Number(paint["line-width"]) || 5)),
      fillOpacity: 0.25,
    };
    if (layer.route) {
      L.geoJSON(layer.data, { style: { weight: 9, color: "#fff", opacity: 0.9 } }).addTo(overlays);
    }
    const geometry = L.geoJSON(layer.data, {
      style: options,
      pointToLayer: (_, latlng) => L.circleMarker(latlng, { radius: 7, ...options }),
      onEachFeature(feature, item) {
        const text = feature.properties?.name || feature.properties?.title;
        if (typeof text === "string") item.bindPopup(label(text));
      },
    }).addTo(overlays);
    if (layer.route && Number.isFinite(layer.distance) && Number.isFinite(layer.duration)) {
      geometry.bindPopup(label((layer.distance / 1609.344).toFixed(1) + " mi · " +
                               Math.round(layer.duration / 60) + " min"));
    }
  }
  data.markers.forEach((marker, i) => {
    const [lng, lat] = marker.coordinates;
    const kind = ["start", "end"].includes(marker.style) ? marker.style : "pin";
    const icon = L.divIcon({ className: "map-pin " + kind, iconSize: [26, 26],
      html: kind === "start" ? "A" : kind === "end" ? "B" : String(i + 1) });
    const text = typeof marker.popup === "string" ? marker.popup : "Point " + (i + 1);
    L.marker([lat, lng], { icon, title: text, alt: text }).addTo(overlays).bindPopup(label(text));
  });
  const bounds = overlays.getBounds();
  function fit() {
    if (bounds.isValid()) map.fitBounds(bounds, { padding: [40, 40], maxZoom: 16 });
    else if (Array.isArray(data.camera?.bounds)) {
      const [w, s, e, n] = data.camera.bounds;
      map.fitBounds([[s, w], [n, e]]);
    } else {
      const [lng, lat] = data.camera?.center || [0, 20];
      map.setView([lat, lng], (data.camera?.zoom ?? 1) + 1);
    }
  }
  port.onmessage = ({ data: reply }) => {
    if (reply.fit) { fit(); return; }
    if (reply.style && reply.style !== style) {
      style = reply.style;
      tiles.redraw();
      return;
    }
    const job = pending.get(reply.id);
    if (!job) return;
    pending.delete(job.id);
    if (!job.cancelled) {
      if (reply.image) {
        if (!images.has(job.tile)) {
          images.set(job.tile, reply.image);
          bytes += reply.image.length;
          while (images.size > 48 || bytes > 12 * 1024 * 1024) {
            const key = images.keys().next().value;
            bytes -= images.get(key).length;
            images.delete(key);
          }
        }
        assign(job, reply.image);
      } else {
        job.done(new Error("No tile"), job.image);
      }
    }
    dispatch();
  };
  port.postMessage({ mounted: true, style });
  fit();
  new ResizeObserver(() => map.invalidateSize()).observe(map.getContainer());
  window.addEventListener("pagehide", () => map.remove(), { once: true });
}
