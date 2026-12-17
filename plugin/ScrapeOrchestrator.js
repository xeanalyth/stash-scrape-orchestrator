/**
 * Scrape Orchestrator UI.
 *
 * Adds a "Scrape preview" button to scene pages.  The backend runs the
 * prioritised scraper tiers, then this UI shows the current values beside the
 * proposed values.  Nothing is written until the user ticks fields and
 * presses Apply; the backend writes through Stash's sceneUpdate mutation.
 *
 * No external dependencies beyond the Stash PluginApi.
 */
(function () {
  "use strict";
  if (window.__ScrapeOrchestratorLoaded) return;
  window.__ScrapeOrchestratorLoaded = true;

  const api = window.PluginApi;
  if (!api || !api.React || !api.patch || typeof api.patch.after !== "function") {
    return;
  }
  const React = api.React;
  const h = React.createElement;
  const PLUGIN_ID = "ScrapeOrchestrator";

  const COLORS = {
    bg: "var(--bs-body-bg, #1f1e1d)",
    panel: "var(--bs-secondary-bg, #282726)",
    line: "var(--bs-border-color, #403e3c)",
    text: "var(--bs-body-color, #cecdc3)",
    muted: "var(--bs-secondary-color, #9a9892)",
    accent: "var(--bs-primary, #4385be)",
    green: "#2e7d32",
    darkBlue: "#174e86",
    ok: "#879a39",
    warn: "#d0a215",
    error: "#d14d41",
  };

  const S = {
    button: {
      position: "fixed", right: "24px", bottom: "82px", zIndex: 2147483000,
      padding: "9px 13px", border: `1px solid ${COLORS.line}`,
      borderRadius: "10px", background: COLORS.panel, color: COLORS.text,
      font: "13px/1.3 system-ui, sans-serif", cursor: "pointer",
      boxShadow: "0 4px 20px rgba(0,0,0,.35)",
    },
    overlay: {
      position: "fixed", inset: 0, zIndex: 2147483001,
      background: "rgba(0,0,0,.67)", display: "flex",
      alignItems: "center", justifyContent: "center", padding: "18px",
    },
    modal: {
      width: "min(1120px, 96vw)", maxHeight: "88vh", overflow: "auto",
      background: COLORS.bg, color: COLORS.text, border: `1px solid ${COLORS.line}`,
      borderRadius: "14px", boxShadow: "0 24px 80px rgba(0,0,0,.65)",
      font: "13px/1.45 system-ui, sans-serif",
    },
    header: {
      display: "flex", alignItems: "center", justifyContent: "space-between",
      gap: "12px", padding: "14px 18px", borderBottom: `1px solid ${COLORS.line}`,
      position: "sticky", top: 0, background: COLORS.bg, zIndex: 2,
    },
    body: { padding: "14px 18px 18px" },
    row: {
      display: "grid", gridTemplateColumns: "24px 110px minmax(0,1fr) minmax(0,1fr)",
      gap: "10px", alignItems: "start", padding: "8px 0",
      borderBottom: `1px solid ${COLORS.line}`,
    },
    cell: { minWidth: 0, overflowWrap: "anywhere", whiteSpace: "pre-wrap" },
    muted: { color: COLORS.muted },
    candidate: {
      display: "flex", flexDirection: "column", gap: "6px",
      alignItems: "stretch", width: "100%",
      textAlign: "left", padding: "8px 10px", marginBottom: "6px",
      background: "transparent", color: COLORS.text,
      border: `1px solid ${COLORS.line}`, borderRadius: "8px", cursor: "pointer",
    },
    candidateActive: { borderColor: COLORS.accent, background: "rgba(67,133,190,.12)" },
    button: {
      padding: "8px 14px", borderRadius: "8px", border: `1px solid ${COLORS.line}`,
      background: COLORS.panel, color: COLORS.text, cursor: "pointer",
      font: "13px/1.2 system-ui, sans-serif",
    },
    primary: {
      padding: "8px 14px", borderRadius: "8px", border: "1px solid transparent",
      background: COLORS.accent, color: "#fff", cursor: "pointer",
      font: "13px/1.2 system-ui, sans-serif", fontWeight: 600,
    },
    error: { color: COLORS.error, whiteSpace: "pre-wrap" },
    ok: { color: COLORS.ok },
  };

  // User-facing names for the internal tier keys. The priority config and
  // backend keep "primary"/"secondary"/"xscrape"/"fallback".
  const TIER_LABELS = {
    primary: "1st Pass",
    secondary: "2nd Pass",
    xscrape: "3rd Pass",
    tertiary: "3rd Pass",
    fallback: "4th Pass",
  };

  function tierLabel(tier) {
    const key = String(tier || "").toLowerCase();
    return TIER_LABELS[key] || tier || "";
  }

  async function gql(query, variables) {
    const response = await fetch("/graphql", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query, variables: variables || {} }),
    });
    const data = await response.json();
    if (data.errors && data.errors.length) {
      throw new Error(data.errors.map((e) => e.message).join("; "));
    }
    return data.data;
  }

  async function runOperation(args) {
    const data = await gql(
      `mutation($a: Map) {
        runPluginOperation(plugin_id: "${PLUGIN_ID}", args: $a)
      }`,
      { a: args },
    );
    // Stash returns the plugin's answer object directly for runPluginOperation
    // (it is not wrapped in an extra {output: ...} envelope).
    let result = data && data.runPluginOperation;
    if (typeof result === "string") {
      try { result = JSON.parse(result); } catch (_) { /* leave as text */ }
    }
    if (result && result.error) {
      throw new Error(String(result.error));
    }
    if (result && Object.prototype.hasOwnProperty.call(result, "output")) {
      return result.output;
    }
    return result;
  }

  // Library folder browser for the scan form.  The backend lists Stash's
  // folder tree (library roots when no folder is open); selecting a folder
  // sets the scan's path filter, which matches that folder and its children.
  function FolderBrowser({ value, onChange }) {
    const [open, setOpen] = React.useState(false);
    const [loading, setLoading] = React.useState(false);
    const [error, setError] = React.useState("");
    const [listing, setListing] = React.useState(null);

    const load = async (params) => {
      setLoading(true);
      setError("");
      try {
        const result = await runOperation({ mode: "folder_list", ...params });
        setListing(result || null);
      } catch (exc) {
        setListing(null);
        setError(String(exc && exc.message || exc));
      } finally {
        setLoading(false);
      }
    };
    const toggle = () => {
      if (open) {
        setOpen(false);
        return;
      }
      setOpen(true);
      load(value ? { path: value } : {});
    };
    const pick = (path) => {
      onChange(path);
      setOpen(false);
    };
    const crumbStyle = {
      padding: "1px 3px", border: "none", background: "transparent",
      color: COLORS.accent, cursor: "pointer", fontSize: "12px",
      textDecoration: "underline",
    };
    const smallButton = {
      padding: "3px 8px", borderRadius: "6px", border: `1px solid ${COLORS.line}`,
      background: COLORS.panel, color: COLORS.text, cursor: "pointer",
      fontSize: "12px", whiteSpace: "nowrap",
    };
    const listingAncestors = (listing && listing.ancestors) || [];
    return h("div", { style: { minWidth: "320px" } },
      h("div", {
        style: { fontSize: "12px", color: COLORS.muted, marginBottom: "3px" },
      }, "Library folder"),
      h("div", { style: { display: "flex", gap: "6px", flexWrap: "wrap" } },
        h("input", {
          readOnly: true, value: value || "All library folders",
          onClick: toggle,
          title: value || "All library folders",
          style: {
            flex: "1 1 220px", minWidth: "180px", padding: "6px",
            borderRadius: "6px", border: `1px solid ${COLORS.line}`,
            background: COLORS.panel, color: COLORS.text, cursor: "pointer",
            fontSize: "12px",
          },
        }),
        h("button", {
          type: "button", style: smallButton, onClick: toggle,
        }, open ? "Close" : "Browse…"),
        value && h("button", {
          type: "button", style: smallButton,
          onClick: () => { onChange(""); setOpen(false); },
        }, "Any folder")),
      open && h("div", {
        style: {
          marginTop: "8px", padding: "8px", borderRadius: "8px",
          border: `1px solid ${COLORS.line}`, background: COLORS.panel,
          maxHeight: "260px", overflow: "auto",
        },
      },
        h("div", {
          style: { display: "flex", flexWrap: "wrap", alignItems: "center",
            gap: "2px", marginBottom: "6px" },
        },
          h("button", {
            type: "button", style: crumbStyle, onClick: () => load({}),
          }, "Library"),
          listingAncestors.map((folder) => h(React.Fragment, { key: folder.id },
            h("span", { style: { ...S.muted, fontSize: "12px" } }, "/"),
            h("button", {
              type: "button", style: crumbStyle,
              onClick: () => load({ parent_id: folder.id }),
            }, folder.basename))),
          listing && listing.folder && h(React.Fragment, null,
            h("span", { style: { ...S.muted, fontSize: "12px" } }, "/"),
            h("span", { style: { fontWeight: 700, fontSize: "12px" } },
              listing.folder.basename))),
        loading && h("div", { style: { ...S.muted, fontSize: "12px" } },
          "Loading folders…"),
        error && h("div", {
          style: { color: COLORS.error, fontSize: "12px" },
        }, error),
        !loading && !error && listing && h("div", null,
          listing.folder && h("div", {
            style: { display: "flex", justifyContent: "space-between",
              alignItems: "center", gap: "8px", marginBottom: "6px" },
          },
            h("span", { style: { ...S.muted, fontSize: "12px" } },
              `${listing.count} subfolder${listing.count === 1 ? "" : "s"}`),
            h("button", {
              type: "button", style: smallButton,
              onClick: () => pick(listing.folder.path),
            }, "Use this folder")),
          (listing.folders || []).length === 0
            && h("div", { style: { ...S.muted, fontSize: "12px" } },
              "No subfolders."),
          (listing.folders || []).map((entry) => h("div", {
            key: entry.id,
            style: { display: "flex", alignItems: "center", gap: "6px",
              padding: "1px 0" },
          },
            h("button", {
              type: "button",
              style: { ...smallButton, flex: "1 1 auto", textAlign: "left",
                background: "transparent", border: "none", color: COLORS.text },
              onClick: () => load({ parent_id: entry.id }),
              title: entry.path,
            }, `▸ ${entry.basename}`),
            h("button", {
              type: "button", style: smallButton,
              onClick: () => pick(entry.path),
            }, "Select"))))));
  }

  // Stash generates screenshots as a background job, so the image is often not
  // on disk yet when the mutation returns.  Poll the plugin until it reports the
  // new file as ready, handing over a cache-busted URL each time so the browser
  // drops the previous cover instead of showing a stale cached image.
  function pollSceneThumbnail(sceneId, onUpdate) {
    // Stash runs screenshot jobs on a single-slot queue, so a generation can
    // sit behind a long apply/dig for a long time.  Check every three seconds
    // for ten minutes, then every fifteen seconds for roughly another two
    // hours; the pending flag is persisted, so a reload resumes the poll.
    const fastTicks = 200;
    const slowTicks = 480;
    const fastDelay = 3000;
    const slowDelay = 15000;
    let timer = null;
    let stopped = false;
    const stop = () => {
      stopped = true;
      if (timer) window.clearTimeout(timer);
      timer = null;
    };
    const tick = async (attempt) => {
      if (stopped) return;
      let data = null;
      try {
        data = await runOperation({
          mode: "thumbnail_status", scene_id: String(sceneId),
        });
      } catch (_) {
        data = null;
      }
      if (stopped) return;
      if (onUpdate) onUpdate(data || {});
      if ((data && data.ready) || attempt >= fastTicks + slowTicks) return;
      const delay = attempt < fastTicks ? fastDelay : slowDelay;
      timer = window.setTimeout(() => tick(attempt + 1), delay);
    };
    tick(0);
    return stop;
  }

  function sceneIdFromProps(props) {
    if (props && props.id) return String(props.id);
    if (props && props.match && props.match.params && props.match.params.id) {
      return String(props.match.params.id);
    }
    const match = window.location.pathname.match(/\/scenes\/(\d+)/);
    return match ? match[1] : null;
  }

  function text(value) {
    if (value == null || value === "") return "";
    if (Array.isArray(value)) {
      return value.map((item) => text(item && (item.name || item.title) || item)).join(", ");
    }
    if (typeof value === "object") {
      return value.name || value.title || JSON.stringify(value);
    }
    return String(value);
  }

  function sameValue(a, b) {
    return text(a).trim() === text(b).trim();
  }

  // Scraper id plus its installed name ("XNXX (xnxx)"), so a reviewer can tell
  // which scraper a candidate came from without knowing the package ids.
  function scraperLabel(candidate, preview) {
    candidate = candidate || {};
    const id = candidate.scraper || "";
    const known = ((preview && preview.scrapers) || [])
      .find((entry) => entry && entry.scraper === id);
    const name = candidate.scraper_name || (known && known.name) || "";
    if (!id) return name || "—";
    return name && name !== id ? `${name} (${id})` : id;
  }

  // Some preview fields (for example best_scraper) carry only the id; resolve
  // the name from the per-scraper stats the same preview stores.
  function scraperLabelForId(id, preview) {
    return scraperLabel({ scraper: id }, preview);
  }

  // Cache key for one candidate image.  The backend keys its uuencoded image
  // cache the same way, so the review pane, the candidate thumbnails and later
  // reloads all resolve to one cached copy.
  function candidateImageKey(sceneId, candidate) {
    candidate = candidate || {};
    return `${sceneId || ""}:${candidate.scraper || ""}:`
      + `${candidate.result_index || 0}:${candidate.result_url || ""}`;
  }

  function candidateImageRequest(sceneId, candidate, preview) {
    candidate = candidate || {};
    preview = preview || {};
    return {
      scene_id: String(sceneId || ""),
      scraper: candidate.scraper || "",
      title: preview.source_title || "",
      url: candidate.source_url || preview.source_url || "",
      result_index: candidate.result_index || 0,
      result_url: candidate.result_url || "",
      url_only: Boolean(preview.url_only),
      generic: Boolean(candidate.generic),
      // The scraper's image URL lets the backend download (and cache) the
      // image without running the scraper again.
      image_url: candidate.image || "",
    };
  }

  // Keeps candidate images discovered for a preview in component state and
  // asks the backend for its uuencoded cache once per scene/result list.  A few
  // missing thumbnails are filled from the stored image URLs per call; the
  // rest stay lazy until that candidate is selected.
  function useCandidateImages(sceneId, preview) {
    const [images, setImages] = React.useState({});
    const remember = React.useCallback((key, src) => {
      if (!key || !src) return;
      setImages((prev) => (prev[key] === src ? prev : { ...prev, [key]: src }));
    }, []);
    const list = (preview && preview.candidates) || [];
    const listKey = list.map((cand) =>
      candidateImageKey(sceneId, cand)).join("|");
    React.useEffect(() => {
      if (!sceneId || !list.length) return undefined;
      let cancelled = false;
      const candidates = list.slice(0, 40).map((cand) =>
        candidateImageRequest(sceneId, cand, preview));
      const applyFound = (data) => {
        if (cancelled || !data || !Array.isArray(data.images)) return false;
        const found = {};
        data.images.forEach((entry) => {
          const cand = list[entry.index];
          if (!cand || !entry.image) return;
          found[candidateImageKey(sceneId, cand)] = entry.image;
        });
        if (Object.keys(found).length) {
          setImages((prev) => ({ ...prev, ...found }));
        }
        return true;
      };
      const request = (fetch) => runOperation({
        mode: "candidate_images",
        scene_id: String(sceneId),
        fetch,
        limit: 8,
        candidates,
      });
      // Paint whatever is already cached first, then fetch the missing
      // thumbnails in the background.  A slow/blocked image never holds up
      // the thumbnails that are ready.
      request(false).then((data) => {
        if (cancelled) return null;
        applyFound(data);
        const missing = ((data && data.images) || []).some((entry) => {
          const cand = list[entry.index] || {};
          return !entry.image && /^https?:/i.test(String(cand.image || ""));
        });
        if (!missing) return null;
        return request(true).then(applyFound);
      }).catch(() => {
        // The cache is an optimisation: thumbnails fall back to the stored
        // image URL or the backend lookup for the selected candidate.
      });
      return () => { cancelled = true; };
    }, [sceneId, listKey]);
    return [images, remember];
  }

  function filenameSearchText(value) {
    return String(value || "")
      .replace(/\.(?:mp4|mkv|avi|mov|wmv|m4v|webm|ts|flv|mpe?g)$/i, "")
      .replace(/_/g, " ")
      .replace(/\b(?:2160p?|1440p?|1080p?|720p?|540p?|480p?|360p?|240p?|4k|8k|uhd|hd)\b/gi, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  // The simple panels (scene page and fallback review) apply the union of the
  // scene's current entities and the selected candidate's entities. Apply
  // receives this exact list and replaces the scene's list with it.
  function mergedEntityNames(currentItems, proposedItems) {
    const seen = new Set();
    const names = [];
    const add = (value) => {
      const name = String(value || "").trim();
      const key = name.toLowerCase().replace(/[^a-z0-9]+/g, "");
      if (!key || seen.has(key)) return;
      seen.add(key);
      names.push(name);
    };
    for (const item of currentItems || []) {
      if (item && item.name) add(item.name);
      else add(item);
    }
    for (const item of proposedItems || []) {
      add((item && (item.matched_name || item.name)) || item);
    }
    return names;
  }

  function fieldRows(current, candidate, includeAll = false, reset = false) {
    candidate = candidate || {};
    includeAll = includeAll || !candidate
      || Object.keys(candidate).length === 0;
    const rows = [];
    const formatValue = (key, value) => (
      key === "urls" && Array.isArray(value) ? value.join("\n") : text(value)
    );
    const isEmptyValue = (value) => {
      if (value == null) return true;
      if (Array.isArray(value)) return value.length === 0;
      if (typeof value === "string") return value.trim() === "";
      return false;
    };
    // What the reviewer would actually change.  A field can be ticked by
    // default (replace everything with the source) even when it already
    // matches; "nothing to change" stays accurate by using this flag.
    const scalarChanged = (currentValue, proposedValue) => (
      !sameValue(currentValue, proposedValue)
      && !isEmptyValue(proposedValue));
    const entityKey = (value) => String(value || "")
      .toLowerCase().replace(/[^a-z0-9]+/g, "");
    const currentEntitySet = (items) => {
      const ids = new Set();
      const names = new Set();
      for (const item of items || []) {
        if (item && item.id) ids.add(String(item.id));
        const name = item && (item.name || item.title);
        if (name) names.add(entityKey(name));
      }
      return { ids, names };
    };
    const hasNewEntity = (currentItems, proposedItems) => {
      const currentSet = currentEntitySet(currentItems);
      return (proposedItems || []).some((item) => {
        if (!item) return false;
        if (item.id && currentSet.ids.has(String(item.id))) return false;
        const name = item.matched_name || item.name || item.title || item;
        return !currentSet.names.has(entityKey(name));
      });
    };
    // Every comparison row starts ticked; the reviewer only needs to untick
    // exceptions.  Empty proposals never overwrite a value on apply.
    const add = (key, label, currentValue, proposedValue, kind) => {
      if (!includeAll && sameValue(currentValue, proposedValue)) return;
      rows.push({
        key, label, kind: kind || "text",
        current: formatValue(key, currentValue),
        proposed: formatValue(key, proposedValue),
        checked: true,
        changed: scalarChanged(currentValue, proposedValue),
      });
    };
    const addMeta = (key, label, currentValue, proposedValue) => {
      if (!includeAll && isEmptyValue(currentValue) && isEmptyValue(proposedValue)) return;
      // A scraper that returns no tags/performers may still mean the old ones
      // should be replaced.  Tick those rows automatically so the reviewer
      // sees that applying will clear the existing list.
      const replaceEmpty = (key === "tags" || key === "performers")
        && !isEmptyValue(currentValue) && isEmptyValue(proposedValue);
      const changed = Array.isArray(proposedValue)
        ? replaceEmpty || hasNewEntity(currentValue, proposedValue)
        : (!sameValue(currentValue, proposedValue)
          && !isEmptyValue(proposedValue));
      rows.push({
        key, label, kind: "meta",
        current: formatValue(key, currentValue),
        proposed: formatValue(key, proposedValue),
        checked: true,
        changed,
      });
    };
    // Title is useful to see even when it already matches.
    rows.push({
      key: "title", label: "Title", kind: "text",
      current: formatValue("title", current.title),
      proposed: formatValue("title", candidate.title),
      checked: true,
      changed: scalarChanged(current.title, candidate.title),
    });
    add("code", "Code", current.code, candidate.code);
    add("date", "Date", current.date, candidate.date);
    add("details", "Details", current.details, candidate.details, "long");
    const currentUrls = Array.isArray(current.urls) ? current.urls : [];
    const candidateUrls = Array.isArray(candidate.urls) ? candidate.urls : [];
    const newUrls = candidateUrls.filter((url) => !currentUrls.includes(url));
    if (includeAll || currentUrls.length || candidateUrls.length) {
      rows.push({
        key: "urls", label: "URLs", kind: "meta",
        current: formatValue("urls", currentUrls),
        proposed: formatValue("urls", candidateUrls),
        checked: true,
        changed: newUrls.length > 0,
      });
    }
    addMeta("studio", "Studio", current.studio && current.studio.name,
            candidate.studio && candidate.studio.name);
    if (!rows.some((row) => row.key === "studio")) {
      // Studio is a single editable field, so keep the row even when neither
      // side has one: the reviewer can type a studio the scraper omitted.
      rows.push({
        key: "studio", label: "Studio", kind: "meta",
        current: formatValue("studio", current.studio && current.studio.name),
        proposed: formatValue("studio",
          candidate.studio && candidate.studio.name),
        checked: true,
        changed: false,
      });
    }
    addMeta("performers", "Performers", current.performers, candidate.performers);
    addMeta("tags", "Tags", current.tags,
            candidate.tag_matches || candidate.tags);
    return rows;
  }

  function Thumb({ src, label, selected, onClick, previewSrc, placeholder }) {
    const [failed, setFailed] = React.useState(false);
    const [hovered, setHovered] = React.useState(false);
    const [videoFailed, setVideoFailed] = React.useState(false);
    React.useEffect(() => { setVideoFailed(false); }, [previewSrc]);
    React.useEffect(() => { setFailed(false); }, [src]);
    const style = {
      width: "100%", height: "auto", aspectRatio: "16 / 9", objectFit: "cover",
      borderRadius: "8px", display: "block",
      border: selected ? `3px solid ${COLORS.ok}` : `1px solid ${COLORS.line}`,
      background: COLORS.panel, cursor: onClick ? "pointer" : "default",
      boxSizing: "border-box",
    };
    const showVideo = Boolean(previewSrc && hovered && !videoFailed);
    return h("div", {
      style: { minWidth: 0, cursor: onClick ? "pointer" : "default" },
      onClick,
      onMouseEnter: previewSrc ? () => setHovered(true) : undefined,
      onMouseLeave: previewSrc ? () => setHovered(false) : undefined,
      title: onClick ? "Click to use this image" : "",
    },
      h("div", { style: { ...S.muted, fontSize: "12px", marginBottom: "4px" } }, label),
      showVideo
        ? h("video", {
            src: previewSrc, poster: src, autoPlay: true, muted: true,
            loop: true, playsInline: true, style,
            onError: () => setVideoFailed(true),
          })
        : src && !failed
          ? h("img", { src, alt: label, style, onError: () => setFailed(true) })
          : h("div", {
              style: { ...style, display: "flex", alignItems: "center",
                justifyContent: "center", color: COLORS.muted, fontSize: "12px" },
            }, src ? "Image unavailable" : (placeholder || "No image yet")));
  }

  function UrlLine({ url, matched, isNew, muted, deleted }) {
    const color = deleted ? COLORS.error
      : matched ? COLORS.ok : muted ? COLORS.muted : COLORS.text;
    return h("div", {
      title: url,
      style: {
        overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
        color, padding: "1px 0", minWidth: 0, flex: "1 1 auto",
        textDecoration: deleted ? "line-through" : "none",
        opacity: deleted ? 0.7 : 1,
      },
    },
      h("a", {
        href: url || undefined,
        target: "_blank",
        rel: "noopener noreferrer",
        onClick: (ev) => ev.stopPropagation(),
        style: {
          color: "inherit", textDecoration: "inherit", cursor: "pointer",
        },
      }, url),
      isNew && h("span", {
        style: { color: COLORS.warn, fontSize: "10px", fontWeight: 700, marginLeft: "6px" },
      }, "NEW"));
  }

  function Pill({ label, kind, detail, excluded, onClick }) {
    const isDelete = kind === "delete";
    const isPlain = kind === "plain";
    const isEqual = kind === "equal";
    const baseColor = isDelete ? COLORS.error
      : isPlain ? COLORS.muted
      : isEqual ? COLORS.ok
      : kind === "create" || kind === "new" ? COLORS.warn
      : kind === "banned" ? COLORS.error
      : kind === "kept" ? COLORS.green
      : kind === "none" ? COLORS.muted : COLORS.ok;
    const color = excluded ? COLORS.muted : baseColor;
    const badge = isDelete ? "DELETE"
      : isPlain || isEqual ? ""
      : kind === "new" ? "NEW"
      : kind === "create" ? "will create"
      : kind === "banned" ? "banned"
      : kind === "kept" ? "kept"
      : kind === "none" ? "none" : "match";
    return h("span", {
      title: onClick ? `${detail || ""} — click to toggle` : (detail || ""),
      onClick: onClick ? (ev) => { ev.stopPropagation(); onClick(); } : undefined,
      style: {
        display: "inline-flex", alignItems: "center", gap: "7px",
        padding: "4px 9px", borderRadius: "999px",
        border: `1px solid ${color}`, background: `${color}1f`,
        color: excluded ? COLORS.muted : COLORS.text,
        fontSize: "12px", opacity: excluded ? 0.55 : 1,
        cursor: onClick ? "pointer" : "default",
        userSelect: "none",
      },
    },
      h("span", {
        style: { textDecoration: excluded ? "line-through" : "none" },
      }, label),
      !isPlain && h("span", {
        style: { color, fontSize: "10px", fontWeight: 700, textTransform: "uppercase" },
      }, badge));
  }

  function CandidateButton({ candidate, active, onClick, disabled, imageSrc,
                             preview }) {
    const title = candidate.title || "(no title)";
    const performers = (candidate.performers || []).map((p) => p.name).join(", ");
    const [imageFailed, setImageFailed] = React.useState(false);
    // A cached image (data URL from the uuencoded image cache) wins over the
    // URL stored with the preview, which may be hotlink-blocked.
    const src = String(imageSrc || candidate.image || "");
    React.useEffect(() => { setImageFailed(false); }, [src]);
    const imageSrcValue = imageFailed ? "" : src;
    const hasImage = /^(https?:|data:)/i.test(imageSrcValue);
    const details = [candidate.date, candidate.studio && candidate.studio.name,
      performers].filter(Boolean).join(" · ");
    return h("button", {
      type: "button",
      onClick,
      disabled,
      style: active ? { ...S.candidate, ...S.candidateActive } : S.candidate,
    },
      h("div", {
        style: { display: "flex", alignItems: "center", gap: "10px" },
      },
        h("span", {
          style: {
            width: "72px", height: "40px", flex: "0 0 auto",
            display: "flex", alignItems: "center", justifyContent: "center",
            overflow: "hidden", borderRadius: "6px",
            background: "rgba(255,255,255,.06)", border: `1px solid ${COLORS.line}`,
          },
        },
          hasImage
            ? h("img", {
              src: imageSrcValue,
              alt: "",
              loading: "lazy",
              decoding: "async",
              onError: () => setImageFailed(true),
              style: { width: "100%", height: "100%", objectFit: "cover" },
            })
            : h("span", { style: { fontSize: "10px", color: COLORS.muted } },
              "no image")),
        h("span", { style: { minWidth: "46px", fontWeight: 600,
          color: candidate.weak ? COLORS.error : COLORS.accent } },
          Number(candidate.score || 0).toFixed(3)),
        candidate.weak && h("span", {
          style: { color: COLORS.error, fontSize: "10px", fontWeight: 700 },
        }, "WEAK"),
        h("span", {
          style: {
            marginLeft: "auto", minWidth: 0, textAlign: "right",
            color: COLORS.muted, fontSize: "12px",
            overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
          },
        },
          candidate.result_index
            ? `${scraperLabel(candidate, preview)} #${Number(candidate.result_index) + 1}`
            : scraperLabel(candidate, preview))),
      h("div", { style: { fontWeight: 600, lineHeight: "1.3" } }, title),
      details && h("div", { style: { ...S.muted, fontSize: "12px" } },
        details),
    );
  }

  // Apply/Keep history, including failed attempts, so a scene's errors are
  // visible in the preview panes instead of only in the worker log.
  function ApplyHistoryList({ entries }) {
    const list = (entries || []).slice().reverse();
    if (!list.length) return null;
    return h("div", {
      style: {
        marginTop: "18px", paddingTop: "14px",
        borderTop: `1px solid ${COLORS.line}`,
      },
    },
      h("div", { style: { fontWeight: 700, marginBottom: "8px" } },
        "Apply history"),
      list.map((entry, index) => {
        const failed = String(entry.status || "") === "failed";
        const action = String(entry.action || "apply");
        const actionLabel = action === "keep" ? "Keep Current"
          : action === "delete" ? "Delete" : "Apply";
        const status = failed ? "Failed"
          : action === "delete" ? "Deleted"
            : action === "keep" ? "Kept" : "Applied";
        const warnings = (entry.warnings || []).slice();
        if (entry.changes && entry.changes.cover_skipped) {
          warnings.push(`cover skipped: ${entry.changes.cover_skipped}`);
        }
        const detail = failed
          ? (entry.error || "apply failed")
          : warnings.join("\n");
        return h("details", {
          key: `${entry.ts || ""}:${entry.scene_id || ""}:`
            + `${entry.action || ""}:${index}`,
          open: failed,
          style: {
            border: `1px solid ${failed ? COLORS.error : COLORS.line}`,
            borderRadius: "8px", padding: "8px 10px", marginBottom: "6px",
            background: COLORS.panel,
          },
        },
          h("summary", {
            style: {
              cursor: "pointer", fontWeight: 600,
              color: failed ? COLORS.error : COLORS.text,
            },
          },
            `${entry.ts || ""} · ${actionLabel} · ${status}`
              + (entry.scraper ? ` · ${entry.scraper}` : "")),
          h("div", {
            style: { marginTop: "6px", fontSize: "12px",
              overflowWrap: "anywhere", whiteSpace: "pre-wrap" },
          },
            detail && h("div", {
              style: { color: failed ? COLORS.error : COLORS.warn },
            }, detail),
            (entry.fields || []).length > 0 && h("div", {
              style: { ...S.muted, marginTop: "4px" },
            }, "Fields: ", (entry.fields || []).join(", ")),
            (entry.changes && Object.keys(entry.changes).length > 0)
              && h("div", { style: { ...S.muted, marginTop: "4px" } },
                "Changes: ",
                Object.entries(entry.changes).map(([key, value]) =>
                  `${key}=${text(value)}`)
                  .join(", "))));
      }),
    );
  }

  function OrganizedHint({ organized }) {
    if (!organized) return null;
    return h("span", {
      style: {
        color: COLORS.ok, border: `1px solid ${COLORS.ok}`,
        borderRadius: "999px", padding: "2px 7px",
        fontSize: "10px", fontWeight: 700, lineHeight: 1.2,
      },
    }, "ALREADY ORGANIZED");
  }

  function DuckSearchButton({ query }) {
    const raw = String(query || "").trim();
    if (!raw) return null;
    // Filenames are usually Studio_Title_Scene_720p.mp4.  Drop the media
    // extension and resolution tokens, split on underscores and quote each
    // part so DuckDuckGo treats them as distinct phrases.
    const withoutExtension = raw.replace(
      /\.(?:mp4|mkv|avi|mov|wmv|m4v|webm|ts|flv|mpe?g)$/i, "");
    const parts = withoutExtension.split("_")
      .map((part) => part.trim())
      .filter((part) => part && !/^(?:2160p?|1440p?|1080p?|720p?|540p?|480p?|360p?|240p?|4k|8k|uhd|hd)$/i.test(part));
    const text = (parts.length ? parts : [withoutExtension])
      .map((part) => {
        const cleaned = part.replace(/"/g, "");
        const numeric = /^\d+(?:[.,]\d+)?$/.test(cleaned);
        const singleWord = !/\s/.test(cleaned);
        return numeric || singleWord ? cleaned : `"${cleaned}"`;
      }).join(" ");
    const href = `https://duckduckgo.com/?q=${encodeURIComponent(text)}`;
    return h("button", {
      type: "button",
      title: `Search DuckDuckGo for ${text}`,
      onClick: () => window.open(href, "_blank", "noopener,noreferrer"),
      style: {
        ...S.button,
        padding: "3px 8px",
        fontSize: "11px",
        fontWeight: 600,
        whiteSpace: "nowrap",
      },
    }, "DuckDuckGo");
  }

  function DiffTable({ rows, setRows, organized, setOrganized,
                       organizedLocked }) {
    return h("div", null,
      rows.length
        ? h("div", null,
          h("div", { style: { ...S.row, ...S.muted, fontWeight: 600 } },
            h("span"), h("span", null, "Field"), h("span", null, "Current"),
            h("span", null, "Proposed")),
          rows.map((row, index) => h("div", { key: row.key, style: S.row },
            h("input", {
              type: "checkbox",
              checked: row.checked,
              onChange: (event) => {
                const next = rows.slice();
                next[index] = { ...row, checked: event.target.checked };
                setRows(next);
              },
            }),
            h("span", { style: { fontWeight: 600 } }, row.label),
            h("span", { style: { ...S.cell, ...S.muted } }, row.current || "—"),
            h("span", { style: S.cell }, row.proposed || "—"),
          )))
        : h("div", { style: S.muted }, "No changed fields in this result."),
      h("div", { style: { ...S.row, borderBottom: "none" } },
        h("span"),
        h("span", { style: { fontWeight: 600 } }, "Organised"),
        h("label", { style: { display: "flex", gap: "6px",
          alignItems: "center", ...S.cell } },
          h("input", {
            type: "checkbox", checked: Boolean(organized),
            disabled: Boolean(organizedLocked),
            onChange: (event) => setOrganized(event.target.checked),
          }),
          h("span", { style: S.muted }, organizedLocked
            ? "Scene is already organised"
            : "Tick to organise this scene after applying"),
          h(OrganizedHint, { organized: Boolean(organizedLocked) })),
        h("span")),
    );
  }

  function ScrapePanel({ sceneId }) {
    const [open, setOpen] = React.useState(false);
    const [loading, setLoading] = React.useState(false);
    const [applying, setApplying] = React.useState(false);
    const [clearing, setClearing] = React.useState(false);
    const [markOrganized, setMarkOrganized] = React.useState(false);
    const [error, setError] = React.useState("");
    const [preview, setPreview] = React.useState(null);
    const [selected, setSelected] = React.useState(0);
    const [rows, setRows] = React.useState([]);
    const [applied, setApplied] = React.useState(false);

    const candidate = preview && preview.candidates[selected];
    // Thumbnails come from the backend's uuencoded image cache when it has a
    // copy, so a revisited preview does not download or re-scrape images.
    const [cachedCandidateImages] = useCandidateImages(sceneId, preview);
    const alreadyOrganized = Boolean(
      preview && preview.scene && preview.scene.organized);

    React.useEffect(() => {
      // Organise by default; already-organised scenes render a locked tick.
      setMarkOrganized(true);
      if (!candidate || !preview) {
        setRows([]);
        return;
      }
      setRows(fieldRows(preview.scene || {}, candidate, true,
        Boolean(preview.filename_only && !preview.deepened)));
    }, [candidate && candidate.scraper, preview]);

    React.useEffect(() => {
      const handler = (ev) => {
        const id = ev && ev.detail && ev.detail.sceneId;
        if (String(id) === String(sceneId)) load();
      };
      window.addEventListener("scrape-orchestrator:open-preview", handler);
      return () => {
        window.removeEventListener("scrape-orchestrator:open-preview", handler);
      };
    }, [sceneId]);

    const load = async () => {
      setOpen(true);
      setLoading(true);
      setError("");
      setPreview(null);
      setSelected(0);
      setApplied(false);
      try {
        const data = await runOperation({ mode: "preview", scene_id: sceneId });
        if (!data || !data.candidates || !data.candidates.length) {
          throw new Error("No scraper returned a candidate.");
        }
        setPreview(data);
        setSelected(0);
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        setLoading(false);
      }
    };

    const apply = async () => {
      if (!candidate || !preview) return;
      if (candidate.weak && !window.confirm(
        `Weak match: score ${Number(candidate.score || 0).toFixed(3)} is below `
        + `${candidate.required_score || "the"} threshold. Apply anyway?`)) {
        return;
      }
      const fields = rows.filter((row) => row.checked).map((row) => row.key);
      let organizeAfter = Boolean(markOrganized) && !alreadyOrganized;
      if (!markOrganized && !alreadyOrganized) {
        organizeAfter = window.confirm(
          "This scene is not organised.\n\n"
          + "Do you want to organise it after applying?");
      }
      if (!fields.length && !organizeAfter) {
        setError("Tick at least one field, or Organised, to apply.");
        return;
      }
      setApplying(true);
      setApplied(false);
      setError("");
      const finalTags = mergedEntityNames(
        (preview.scene || {}).tags,
        candidate.tag_matches || candidate.tags);
      const finalPerformers = mergedEntityNames(
        (preview.scene || {}).performers, candidate.performers);
      try {
        await runOperation({
          mode: "apply",
          scene_id: sceneId,
          scraper: candidate.scraper,
          title: preview.source_title,
          url: candidate.source_url || preview.source_url,
          result_index: candidate.result_index || 0,
          result_url: candidate.result_url || "",
          url_only: Boolean(preview && preview.url_only),
          generic: Boolean(candidate.generic),
          fields,
          organized: organizeAfter,
          performers: finalPerformers,
          tags: finalTags,
        });
        // Refresh just this panel with AJAX.  Reloading the whole Stash page
        // was the only full refresh left; the scene page stays mounted.
        try {
          const fresh = await runOperation({
            mode: "scene_current", scene_id: sceneId,
          });
          if (fresh && fresh.scene) {
            setPreview((prev) => (prev
              ? { ...prev, scene: fresh.scene } : prev));
          }
        } catch (_) {
          // The apply succeeded; a stale panel beats a page reload.
        }
        setApplied(true);
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        setApplying(false);
      }
    };

    const clearCurrent = async () => {
      if (!window.confirm(
        "Clear all metadata from this scene?\n\n"
        + "Title, code, details, director, date, studio, performers, tags, "
        + "movies, groups, galleries, cover, rating, Stash IDs and external "
        + "URLs are removed.\n\n"
        + "Jellyfin links, oshash/phash fingerprints and generated previews "
        + "are kept, and a fresh thumbnail is taken from the video.")) {
        return;
      }
      setClearing(true);
      setError("");
      try {
        const data = await runOperation({
          mode: "clear_current", scene_id: sceneId,
        });
        if (data && data.scene) {
          setPreview((prev) => (prev ? { ...prev, scene: data.scene } : prev));
          setRows(fieldRows(data.scene, candidate || {}, true,
            Boolean(preview && preview.filename_only && !preview.deepened)));
        }
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        setClearing(false);
      }
    };

    const close = () => {
      if (applying || clearing) return;
      setOpen(false);
      setError("");
    };

    if (!open) return null;

    return h("div", { style: S.overlay, onMouseDown: (e) => {
        if (e.target === e.currentTarget) close();
      } },
        h("div", { style: S.modal, onMouseDown: (e) => e.stopPropagation() },
          h("div", { style: S.header },
            h("div", null,
              h("div", { style: { fontWeight: 700, fontSize: "15px" } },
                "Scrape preview"),
              h("div", { style: { ...S.muted, fontSize: "12px" } },
                `scene ${sceneId} · nothing is written until you apply`),
            ),
            h("button", { type: "button", style: S.button, onClick: close },
              "Close"),
          ),
          h("div", { style: S.body },
            loading && h("div", null, "Searching prioritised scrapers…"),
            error && h("div", { style: { ...S.error, marginBottom: "10px" } }, error),
            applied && h("div", {
              style: { ...S.ok, marginBottom: "10px" },
            }, "Applied — current values refreshed."),
            preview && h("div", null,
              h("div", { style: { display: "grid", gridTemplateColumns: "minmax(280px, 390px) minmax(0,1fr)", gap: "18px" } },
                h("div", null,
                  h("div", { style: { ...S.muted, marginBottom: "8px" } },
                    `${preview.candidates.length} candidate(s); best ${preview.best_scraper
                      ? scraperLabelForId(preview.best_scraper, preview)
                      : "—"}`),
                  preview.candidates.map((item, index) =>
                    h(CandidateButton, {
                      key: `${item.scraper}-${index}`,
                      candidate: item,
                      preview,
                      imageSrc: cachedCandidateImages[
                        candidateImageKey(sceneId, item)],
                      active: index === selected,
                      onClick: () => setSelected(index),
                    })),
                ),
                h("div", null,
                  candidate && h("div", null,
                    h("div", { style: { display: "flex", gap: "8px", alignItems: "center", marginBottom: "8px", flexWrap: "wrap" } },
                      h("span", { style: { color: COLORS.accent, fontWeight: 700 } },
                        Number(candidate.score || 0).toFixed(3)),
                      h("span", { style: S.muted },
                        `${scraperLabel(candidate, preview)} · ${candidate.seconds}s · `
                        + tierLabel(candidate.tier)),
                    ),
                    h("div", { style: { ...S.muted, marginBottom: "10px" } },
                      candidate.reason || ""),
                    candidate.weak && h("div", {
                      style: { color: COLORS.error, fontWeight: 600,
                        marginBottom: "10px" },
                    }, `Weak match — score ${Number(candidate.score || 0).toFixed(3)}`
                      + ` is below ${candidate.required_score || "the"} threshold.`
                      + " Verify before applying."),
                    h(DiffTable, {
                      rows, setRows,
                      organized: markOrganized,
                      setOrganized: setMarkOrganized,
                      organizedLocked: alreadyOrganized,
                    }),
                    h(ApplyHistoryList, {
                      entries: preview.apply_history,
                    }),
                    h("div", { style: { display: "flex", justifyContent: "flex-end", alignItems: "center", gap: "8px", marginTop: "16px", flexWrap: "wrap" } },
                      h("div", { style: { display: "flex", gap: "8px" } },
                        h("button", {
                          type: "button", style: S.button,
                          disabled: applying || clearing,
                          onClick: clearCurrent,
                        }, clearing ? "Clearing…" : "Clear current data"),
                        h("button", { type: "button", style: S.button, onClick: close }, "Cancel"),
                        h("button", {
                          type: "button", style: applying || clearing ? { ...S.primary, background: COLORS.muted, borderColor: COLORS.muted, color: "#1f1e1d", opacity: 0.7, cursor: "wait" } : S.primary, disabled: applying || clearing,
                          onClick: apply,
                        }, applying ? "Applying…" : "Apply selected"),
                      ),
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
    );
  }

  const PAGE_PATH = "/scrapeorchestrator";

  function navigate(url) {
    history.pushState({}, "", url);
    window.dispatchEvent(new PopStateEvent("popstate", { state: {} }));
  }

  function BulkReview({ onClose, fullPage }) {
    const [state, setState] = React.useState(null);
    const [error, setError] = React.useState("");
    const [showForm, setShowForm] = React.useState(false);
    const [scope, setScope] = React.useState("missing");
    const [folder, setFolder] = React.useState("");
    const [limit, setLimit] = React.useState(50);
    const [index, setIndex] = React.useState(0);
    const [current, setCurrent] = React.useState(null);
    const [selected, setSelected] = React.useState(0);
    const [rows, setRows] = React.useState([]);
    const [applying, setApplying] = React.useState(false);
    const [clearing, setClearing] = React.useState(false);
    const [markOrganized, setMarkOrganized] = React.useState(false);
    const [candidateImage, setCandidateImage] = React.useState("");
    const imageCache = React.useRef({});
    const lastStatusRef = React.useRef("");

    const refresh = async () => {
      try {
        const data = await runOperation({ mode: "scan_status" });
        const next = data || { status: "none", items: [] };
        // Avoid re-rendering the whole page every poll when nothing changed.
        const serialized = JSON.stringify(next);
        if (serialized !== lastStatusRef.current) {
          lastStatusRef.current = serialized;
          setState(next);
        }
        setError("");
        return data;
      } catch (exc) {
        setError(String(exc && exc.message || exc));
        return null;
      }
    };

    React.useEffect(() => {
      refresh();
      const timer = setInterval(refresh, 2000);
      return () => clearInterval(timer);
    }, []);

    const pending = (state && state.items) || [];
    const item = pending[index] || null;

    React.useEffect(() => {
      if (index > Math.max(0, pending.length - 1)) {
        setIndex(Math.max(0, pending.length - 1));
      }
    }, [pending.length]);

    React.useEffect(() => {
      setCurrent(null);
      setRows([]);
      setSelected(0);
      if (!item) return;
      let cancelled = false;
      runOperation({ mode: "review_get", scene_id: item.id }).then((data) => {
        if (cancelled) return;
        setCurrent(data);
        const preview = data.preview || {};
        const candidate = (preview.candidates || [])[0] || {};
        setRows(fieldRows(preview.scene || {}, candidate, true,
          Boolean(preview.filename_only && !preview.deepened)));
      }).catch((exc) => {
        if (!cancelled) setError(String(exc && exc.message || exc));
      });
      return () => { cancelled = true; };
    }, [item && item.id]);

    const preview = current && current.preview;
    const candidate = preview && (preview.candidates || [])[selected];
    // Candidate thumbnails and the big preview both read the backend's
    // uuencoded image cache, so revisiting a preview avoids re-downloads.
    const [cachedCandidateImages, rememberCandidateImage] =
      useCandidateImages(item && item.id, preview);
    const alreadyOrganized = Boolean(
      preview && preview.scene && preview.scene.organized);

    React.useEffect(() => {
      // Ticked by default: applying organises the scene unless the reviewer
      // unticks it (which triggers a confirmation prompt).
      setMarkOrganized(true);
    }, [item && item.id]);

    const externalUrl = candidate
      ? (candidate.source_url || (candidate.urls || [])[0] || preview.source_url)
      : preview && preview.source_url;

    const hasReviewChanges = coverChoice === "scraper"
      || deleteTags.length > 0
      || deletePerformers.length > 0
      || rows.some((row) => row.checked && row.changed);
    const nothingToChange = Boolean(current && candidate) && !hasReviewChanges;

    React.useEffect(() => {
      setCandidateImage("");
      setCoverChoice(preview && preview.filename_only && !preview.deepened
        ? "scraper" : "current");
      setExcludedPerformers([]);
      setExcludedTags([]);
      setExcludeStudio(false);
      setDeletePerformers([]);
      setDeleteTags([]);
      setDeleteUrls([]);
      if (!item || !candidate || !preview) return;
      const key = candidateImageKey(item.id, candidate);
      const cached = cachedCandidateImages[key] || imageCache.current[key];
      if (cached) {
        imageCache.current[key] = cached;
        setCandidateImage(cached);
        return;
      }
      let cancelled = false;
      let probe = null;
      const show = (src) => {
        if (cancelled || !src) return;
        imageCache.current[key] = src;
        rememberCandidateImage(key, src);
        setCandidateImage(src);
      };
      // Last resort: let the browser load the preview's stored image URL
      // directly (it may work even when the plugin cannot reach the site).
      const probeDirect = () => {
        if (cancelled) return;
        const direct = String(candidate.image || "");
        if (!/^(https?:|data:)/i.test(direct)) return;
        probe = new Image();
        probe.onload = () => show(direct);
        probe.onerror = () => {};
        probe.src = direct;
      };
      // Ask the backend first: it serves the cached data URL, or downloads and
      // caches the stored image URL using the scraper result only as a
      // fallback.
      runOperation({
        mode: "candidate_image",
        ...candidateImageRequest(item.id, candidate, preview),
      }).then((data) => {
        if (cancelled) return;
        const src = data && data.image;
        if (src) show(src);
        else probeDirect();
      }).catch(() => probeDirect());
      return () => {
        cancelled = true;
        if (probe) {
          probe.onload = null;
          probe.onerror = null;
        }
      };
    }, [item && item.id, candidate && candidate.scraper,
        candidate && candidate.image,
        candidate && candidate.source_url,
        preview && preview.source_url]);

    const choose = (nextIndex) => {
      setSelected(nextIndex);
      if (preview) {
        setRows(fieldRows(preview.scene || {},
          (preview.candidates || [])[nextIndex] || {},
          true,
          Boolean(preview.filename_only && !preview.deepened)));
      }
    };

    const start = async () => {
      setError("");
      setShowForm(false);
      try {
        await runOperation({
          mode: "scan_enqueue",
          scope,
          folder,
          limit: String(limit),
        });
        await refresh();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      }
    };

    const mark = async (status) => {
      if (!item) return;
      try {
        await runOperation({ mode: "review_mark", scene_id: item.id, status });
        await refresh();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      }
    };

    const apply = async () => {
      if (!candidate || !preview || !item) return;
      if (candidate.weak && !window.confirm(
        `Weak match: score ${Number(candidate.score || 0).toFixed(3)} is below `
        + `${candidate.required_score || "the"} threshold. Apply anyway?`)) {
        return;
      }
      const fields = rows.filter((row) => row.checked).map((row) => row.key);
      if (coverChoice === "scraper" && !fields.includes("cover")) {
        fields.push("cover");
      }
      let organizeAfter = Boolean(markOrganized) && !alreadyOrganized;
      if (!markOrganized && !alreadyOrganized) {
        organizeAfter = window.confirm(
          "This scene is not organised.\n\n"
          + "Do you want to organise it after applying?");
      }
      if (!fields.length && !organizeAfter) {
        // Nothing to apply: treat the button as "Next".
        await mark("ignored");
        return;
      }
      setApplying(true);
      setError("");
      const finalTags = mergedEntityNames(
        (preview.scene || {}).tags,
        candidate.tag_matches || candidate.tags);
      const finalPerformers = mergedEntityNames(
        (preview.scene || {}).performers, candidate.performers);
      try {
        await runOperation({
          mode: "apply",
          scene_id: item.id,
          scraper: candidate.scraper,
          title: preview.source_title,
          url: candidate.source_url || preview.source_url,
          result_index: candidate.result_index || 0,
          result_url: candidate.result_url || "",
          url_only: Boolean(preview && preview.url_only),
          generic: Boolean(candidate.generic),
          fields,
          organized: organizeAfter,
          performers: finalPerformers,
          tags: finalTags,
        });
        await mark("applied");
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        setApplying(false);
      }
    };

    const clearCurrent = async () => {
      if (!item) return;
      if (!window.confirm(
        "Clear all metadata from this scene?\n\n"
        + "Title, code, details, director, date, studio, performers, tags, "
        + "movies, groups, galleries, cover, rating, Stash IDs and external "
        + "URLs are removed.\n\n"
        + "Jellyfin links, oshash/phash fingerprints and generated previews "
        + "are kept, and a fresh thumbnail is taken from the video.")) {
        return;
      }
      setClearing(true);
      setError("");
      try {
        const data = await runOperation({
          mode: "clear_current", scene_id: String(item.id),
        });
        if (data && data.scene) {
          setCurrent((prev) => (prev ? {
            ...prev,
            preview: {
              ...(prev.preview || {}),
              scene: data.scene,
              // clear_current returns the item to review, which stamps a new
              // preview revision. Adopt it so a Keep Current queued from this
              // pane is not rejected as a stale preview.
              ...(data.preview_rev ? { rev: data.preview_rev } : {}),
            },
          } : prev));
          setRows(fieldRows(data.scene, candidate || {}, true,
            Boolean(preview && preview.filename_only && !preview.deepened)));
        }
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        setClearing(false);
      }
    };

    const counts = (state && state.counts) || {};
    const progress = state && state.total
      ? Math.min(1, (state.scanned || 0) / state.total) : 0;

    const outerStyle = fullPage
      ? {
          position: "fixed", inset: 0, zIndex: 2147483000,
          padding: "18px", overflow: "auto", background: COLORS.bg,
        }
      : S.overlay;
    const innerStyle = fullPage
      ? { ...S.modal, width: "min(1400px, 100%)", maxHeight: "none", margin: "0 auto" }
      : S.modal;
    return h("div", { style: outerStyle, onMouseDown: fullPage ? undefined : (e) => {
      if (e.target === e.currentTarget) onClose();
    } },
      h("div", { style: innerStyle, onMouseDown: (e) => e.stopPropagation() },
        h("div", { style: S.header },
          h("div", null,
            h("div", { style: { fontWeight: 700, fontSize: "15px" } },
              "Bulk scrape review"),
            h("div", { style: { ...S.muted, fontSize: "12px" } },
              "Scan runs in the background; you can close this and come back.")),
          h("button", { type: "button", style: S.button, onClick: onClose },
            fullPage ? "Back to scenes" : "Close"),
        ),
        h("div", { style: S.body },
          error && h("div", { style: { ...S.error, marginBottom: "10px" } }, error),
          (!state || state.status === "none" || showForm) && h("div", null,
            h("div", { style: { display: "grid", gap: "10px", maxWidth: "620px" } },
              h("label", null, "Scope",
                h("select", {
                  value: scope, onChange: (e) => setScope(e.target.value),
                  style: { marginLeft: "10px", padding: "5px" },
                },
                  h("option", { value: "missing" }, "Missing metadata"),
                  h("option", { value: "unorganized" }, "Unorganized (organized = No)"),
                  h("option", { value: "all" }, "All scenes"))),
              h(FolderBrowser, { value: folder, onChange: setFolder }),
              h("label", null, "Limit",
                h("input", {
                  type: "number", min: 1, max: 200, value: limit,
                  onChange: (e) => setLimit(Number(e.target.value) || 1),
                  style: { marginLeft: "10px", padding: "5px", width: "100px" },
                })),
              h("div", { style: { display: "flex", gap: "8px", marginTop: "8px" } },
                h("button", { type: "button", style: S.primary, onClick: start },
                  "Start scan"),
                state && state.status !== "none" && h("button", {
                  type: "button", style: S.button,
                  onClick: () => setShowForm(false),
                }, "Back to review")),
            ),
          ),
          state && state.status !== "none" && !showForm && h("div", null,
            h("div", { style: { display: "flex", gap: "12px", alignItems: "center", flexWrap: "wrap", marginBottom: "10px" } },
              h("span", null, `Scan: ${state.status}`),
              h("span", { style: S.muted },
                `${state.scanned || 0} / ${state.total || 0} scanned`),
              Object.keys(counts).length > 0 && h("span", { style: S.muted },
                Object.entries(counts).map(([k, v]) => `${k}: ${v}`).join(" · ")),
              h("button", { type: "button", style: S.button,
                onClick: () => setShowForm(true) }, "New scan")),
            h("div", { style: { height: "6px", background: COLORS.line, borderRadius: "3px", overflow: "hidden", marginBottom: "14px" } },
              h("div", { style: { height: "100%", width: `${progress * 100}%`, background: COLORS.accent } })),
            state.scan_warning && h("div", {
              role: "status",
              style: { marginBottom: "12px", padding: "8px 10px",
                borderRadius: "8px", border: `1px solid ${COLORS.warn}`,
                background: "rgba(208,162,21,.12)", fontSize: "12px" },
            }, state.scan_warning),
            pending.length === 0 && h("div", { style: S.muted },
              state.status === "running"
                ? "Scan is running; results will appear here as they finish."
                : "No pending results. Start a new scan to review more scenes."),
            pending.length > 0 && h("div", null,
              h("div", { style: { display: "flex", gap: "10px", alignItems: "center", flexWrap: "wrap", marginBottom: "8px" } },
                h("button", { type: "button", style: S.button,
                  disabled: index <= 0,
                  onClick: () => setIndex(Math.max(0, index - 1)) }, "Previous"),
                h("button", { type: "button", style: S.button,
                  disabled: index >= pending.length - 1,
                  onClick: () => setIndex(index + 1) }, "Next"),
                h("button", { type: "button", style: S.button,
                  onClick: () => mark("ignored") }, "Ignore"),
                h("span", { style: S.muted },
                  `${index + 1} / ${pending.length}`)),
              h("div", { style: { ...S.muted, marginBottom: "8px" } },
                item.file || item.title || `scene ${item.id}`),
              current && preview && h("div", { style: { display: "grid", gridTemplateColumns: "minmax(280px, 390px) minmax(0,1fr)", gap: "18px" } },
                h("div", null,
                  (preview.candidates || []).map((cand, i) =>
                    h(CandidateButton, {
                      key: `${cand.scraper}-${i}`,
                      candidate: cand,
                      preview,
                      imageSrc: cachedCandidateImages[
                        candidateImageKey(item && item.id, cand)],
                      active: i === selected,
                      onClick: () => choose(i),
                    })),
                ),
                h("div", null,
                  candidate && h("div", null,
                    h("div", { style: { display: "flex", gap: "8px", alignItems: "center", marginBottom: "8px", flexWrap: "wrap" } },
                      h("span", { style: { color: COLORS.accent, fontWeight: 700 } },
                        Number(candidate.score || 0).toFixed(3)),
                      h("span", { style: S.muted },
                        `${scraperLabel(candidate, preview)} · ${candidate.seconds}s · `
                        + tierLabel(candidate.tier))),
                    h("div", { style: { ...S.muted, marginBottom: "10px" } },
                      candidate.reason || ""),
                    h(DiffTable, {
                      rows, setRows,
                      organized: markOrganized,
                      setOrganized: setMarkOrganized,
                      organizedLocked: alreadyOrganized,
                    }),
                    nothingToChange && h("div", {
                      style: { ...S.muted, marginTop: "12px" },
                    }, "Nothing to review — everything already matches."),
                    h("div", { style: { display: "flex", justifyContent: "flex-end", alignItems: "center", gap: "8px", marginTop: "16px", flexWrap: "wrap" } },
                      h("div", { style: { display: "flex", gap: "8px" } },
                        h("button", {
                          type: "button", style: S.button,
                          disabled: applying || clearing,
                          onClick: clearCurrent,
                        }, clearing ? "Clearing…" : "Clear current data"),
                        h("button", { type: "button", style: S.button,
                          onClick: () => mark("ignored") }, "Ignore"),
                        h("button", {
                          type: "button", style: applying || clearing
                            ? { ...S.primary, background: COLORS.muted, borderColor: COLORS.muted, color: "#1f1e1d", opacity: 0.7, cursor: "wait" }
                            : nothingToChange ? S.button : S.primary,
                          disabled: applying || clearing,
                          onClick: apply,
                        }, applying ? "Applying…" : nothingToChange ? "Next" : "Apply Proposed")),
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

  class OrchestratorErrorBoundary extends React.Component {
    constructor(props) {
      super(props);
      this.state = { error: null };
    }
    static getDerivedStateFromError(error) {
      return { error };
    }
    render() {
      if (this.state.error) {
        return h("div", { style: { padding: "20px", color: COLORS.error } },
          h("h2", null, "Scrape Orchestrator error"),
          h("pre", { style: { whiteSpace: "pre-wrap" } },
            String(this.state.error && (this.state.error.stack || this.state.error))));
      }
      return this.props.children;
    }
  }

  function GeneralSettingsTab() {
    const [excludeTags, setExcludeTags] = React.useState([]);
    const [keepPrefixes, setKeepPrefixes] = React.useState([]);
    const [tagInput, setTagInput] = React.useState("");
    const [prefixInput, setPrefixInput] = React.useState("");
    const [loading, setLoading] = React.useState(false);
    const [saving, setSaving] = React.useState(false);
    const [error, setError] = React.useState("");
    const [saved, setSaved] = React.useState(false);
    const btn = {
      ...S.button, position: "static", right: "auto", bottom: "auto",
      zIndex: "auto", boxShadow: "none",
    };
    const inputStyle = {
      flex: "1 1 240px", minWidth: "180px", boxSizing: "border-box",
      padding: "7px 9px", borderRadius: "8px",
      border: `1px solid ${COLORS.line}`, background: COLORS.bg,
      color: COLORS.text, font: "13px/1.2 system-ui, sans-serif",
    };

    const applyData = (data) => {
      setExcludeTags((data && data.exclude_tags) || []);
      setKeepPrefixes((data && data.keep_url_prefixes) || []);
    };
    const load = async () => {
      setLoading(true);
      setError("");
      try {
        applyData(await runOperation({ mode: "general_settings" }));
        setSaved(false);
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        setLoading(false);
      }
    };
    React.useEffect(() => { load(); }, []);

    const addValue = (raw, values, setValues) => {
      const text = String(raw || "").trim();
      if (!text) return;
      if (!values.some((value) => value.toLowerCase() === text.toLowerCase())) {
        setValues([...values, text]);
      }
      setSaved(false);
    };
    const removeValue = (target, values, setValues) => {
      setValues(values.filter((value) => value !== target));
      setSaved(false);
    };

    const save = async () => {
      setSaving(true);
      setError("");
      setSaved(false);
      try {
        const data = await runOperation({
          mode: "general_settings_save",
          exclude_tags: excludeTags,
          keep_url_prefixes: keepPrefixes,
        });
        applyData(data);
        setSaved(true);
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        setSaving(false);
      }
    };

    const pill = (value, values, setValues, color) => h("span", {
      key: value,
      style: {
        display: "inline-flex", alignItems: "center", gap: "6px",
        padding: "3px 6px 3px 9px", borderRadius: "999px",
        border: `1px solid ${color || COLORS.line}`,
        background: COLORS.bg, color: color || COLORS.text,
        fontSize: "12px", lineHeight: 1.3, overflowWrap: "anywhere",
      },
    },
      value,
      h("button", {
        type: "button",
        title: `Remove ${value}`,
        onClick: () => removeValue(value, values, setValues),
        style: {
          border: "none", background: "transparent", color: "inherit",
          cursor: "pointer", padding: "0 2px", fontSize: "14px",
          lineHeight: 1,
        },
      }, "×"));

    const section = (title, hint, placeholder, values, setValues,
                     input, setInput, color) => h("div", {
      style: {
        background: COLORS.bg, border: `1px solid ${COLORS.line}`,
        borderRadius: "8px", padding: "10px 12px", marginBottom: "10px",
      },
    },
      h("div", { style: { fontWeight: 700, marginBottom: "2px" } }, title),
      h("div", {
        style: { ...S.muted, fontSize: "11px", marginBottom: "8px" },
      }, hint),
      h("div", {
        style: { display: "flex", gap: "6px", flexWrap: "wrap",
          marginBottom: values.length ? "8px" : "0" },
      },
        values.length === 0 && h("div", { style: S.muted }, "Nothing added yet."),
        values.map((value) => pill(value, values, setValues, color))),
      h("div", { style: { display: "flex", gap: "6px", flexWrap: "wrap" } },
        h("input", {
          type: "text", value: input, placeholder,
          onChange: (event) => setInput(event.target.value),
          onKeyDown: (event) => {
            if (event.key === "Enter") {
              event.preventDefault();
              addValue(input, values, setValues);
              setInput("");
            }
          },
          style: inputStyle,
        }),
        h("button", {
          type: "button", style: btn,
          onClick: () => { addValue(input, values, setValues); setInput(""); },
        }, "Add")));

    return h("section", {
      style: {
        background: COLORS.panel, border: `1px solid ${COLORS.line}`,
        borderRadius: "10px", padding: "14px", marginBottom: "16px",
      },
    },
      h("div", {
        style: { display: "flex", alignItems: "center", gap: "8px",
          flexWrap: "wrap", marginBottom: "10px" },
      },
        h("div", { style: { fontWeight: 700 } }, "Settings"),
        h("div", { style: S.muted },
          "Tags excluded from every scrape, and URLs kept when clearing data."),
        h("div", { style: { marginLeft: "auto", display: "flex", gap: "6px" } },
          h("button", {
            type: "button", style: btn, disabled: loading || saving,
            onClick: load,
          }, loading ? "Loading…" : "Reload"),
          h("button", {
            type: "button",
            style: saving ? { ...S.primary, opacity: 0.7 } : S.primary,
            disabled: loading || saving,
            onClick: save,
          }, saving ? "Saving…" : "Save"))),
      error && h("div", { style: { ...S.error, marginBottom: "8px" } }, error),
      saved && h("div", { style: { ...S.ok, marginBottom: "8px" } }, "Saved."),
      section("Exclude Tags",
        "These tags are removed from every scrape result and never applied.",
        "Add a tag to exclude…",
        excludeTags, setExcludeTags, tagInput, setTagInput, COLORS.error),
      section("URLs to Keep when clearing data",
        "Scene URLs starting with one of these prefixes are kept when "
        + "clearing data (other Stash instances, Jellyfin links, etc.).",
        "Add a URL prefix, e.g. http://jellyfin:8096",
        keepPrefixes, setKeepPrefixes, prefixInput, setPrefixInput,
        COLORS.accent),
      h("div", { style: { ...S.muted, fontSize: "11px" } },
        "Saved to scraper-settings.json and used by the next preview, scan, "
        + "apply or clear."));
  }

  // Checks Stash's Metadata Providers -> Scrapers list for the xscrape package
  // source and the installation state of the whole collection.  When either
  // is missing it asks before adding the source / installing the packages.
  function XScrapeSetupCard({ status, error, busy, notice, setupError,
    dismissed, onSetup, onDismiss, onReload }) {
    if (!status && !error) return null;
    const btn = {
      ...S.button, position: "static", right: "auto", bottom: "auto",
      zIndex: "auto", boxShadow: "none",
    };
    const card = (children, alert) => h("div", {
      style: {
        background: COLORS.bg,
        border: `1px solid ${alert ? COLORS.error : COLORS.line}`,
        borderRadius: "8px", padding: "10px 12px", marginBottom: "10px",
        fontSize: "12px", lineHeight: 1.5,
      },
    }, children);
    if (!status) {
      return card([
        h("div", { style: { fontWeight: 700, marginBottom: "4px" } },
          "xscrape setup"),
        h("div", { style: S.muted },
          "Could not check Stash's package sources: " + (error || "")),
        h("div", { style: { marginTop: "8px" } },
          h("button", { type: "button", style: btn, onClick: onReload },
            "Check again")),
      ], false);
    }
    if (status.error) {
      return card([
        h("div", { style: { fontWeight: 700, marginBottom: "4px" } },
          "xscrape setup"),
        h("div", { style: S.error }, status.error),
        h("div", { style: { marginTop: "8px" } },
          h("button", { type: "button", style: btn, onClick: onReload },
            "Check again")),
      ], false);
    }
    const installed = Number(status.installed) || 0;
    const outdated = (status.outdated || []).length;
    const available = status.available || 0;
    // Nothing to do: keep the page quiet when the source is in Metadata
    // Providers, at least one xscrape scraper is installed (the reviewer does
    // not have to take the whole collection) and those packages are current.
    if (status.configured && installed > 0 && outdated === 0 && !setupError) {
      return null;
    }
    const needsSetup = !status.configured || installed === 0;
    const summary = status.configured
      ? `Package source in Metadata Providers · ${installed}`
        + `/${available} xscrape packages installed`
      : "The XScrape package source is not in Stash's Metadata Providers.";
    const lines = [];
    let prompt = null;
    if (!status.configured) {
      lines.push(h("div", { style: S.muted },
        "Add it to Metadata Providers → Scrapers so the xscrape scrapers "
        + "are available to Stash and the Scraper Phases lists."));
      prompt = installed > 0
        ? "Add the XScrape source to Metadata Providers?"
        : `Add the XScrape source to Metadata Providers and install the `
          + `collection (${available || "all"} scrapers)?`;
    } else if (installed === 0) {
      lines.push(h("div", { style: S.muted },
        "No XScrape scrapers are installed yet. You only need the sites you "
        + "use; this installs the whole collection."));
      prompt = `Install the xscrape collection (${available || "all"} `
        + `scrapers)?`;
    } else if (outdated > 0) {
      lines.push(h("div", { style: S.muted },
        `${outdated} installed xscrape package`
        + `${outdated === 1 ? " has" : "s have"} an update available.`));
      prompt = `Update ${outdated} xscrape package`
        + `${outdated === 1 ? "" : "s"}?`;
    }
    if (notice) {
      lines.push(h("div", { style: { ...S.ok, marginTop: "4px" } }, notice));
    }
    if (setupError) {
      lines.push(h("div", { style: { ...S.error, marginTop: "4px" } },
        setupError));
    }
    let controls = null;
    if (dismissed) {
      controls = h("div", { style: { marginTop: "8px" } },
        h("button", {
          type: "button", style: btn, onClick: () => onDismiss(false),
        }, "Show setup prompt"));
    } else {
      controls = h("div", {
        style: { display: "flex", gap: "6px", flexWrap: "wrap",
          marginTop: "8px", alignItems: "center" },
      },
        h("span", null, prompt),
        h("button", {
          type: "button",
          style: busy ? { ...S.primary, opacity: 0.7 } : S.primary,
          disabled: busy,
          onClick: () => onSetup({
            add_source: !status.configured,
            install: true,
            update: true,
          }),
        }, busy
          ? "Working…"
          : (!status.configured ? "Add & install"
            : (installed === 0 ? "Install collection"
              : `Update ${outdated}`))),
        h("button", {
          type: "button", style: btn, disabled: busy,
          onClick: () => onDismiss(true),
        }, "Not now"));
    }
    return card([
      h("div", { style: { fontWeight: 700, marginBottom: "4px" } },
        "xscrape setup"),
      h("div", { style: { ...S.muted, marginBottom: "4px" } },
        "Scrape Orchestrator works best with the XScrape scrapers "
        + "collection."),
      h("div", { style: S.muted }, summary),
      ...lines,
      controls,
    ], needsSetup || outdated > 0);
  }

  function SettingsTab() {
    const [scrapers, setScrapers] = React.useState([]);
    const [primary, setPrimary] = React.useState([]);
    const [secondary, setSecondary] = React.useState([]);
    const [tertiary, setTertiary] = React.useState([]);
    const [excluded, setExcluded] = React.useState([]);
    const [query, setQuery] = React.useState("");
    const [loading, setLoading] = React.useState(false);
    const [saving, setSaving] = React.useState(false);
    const [error, setError] = React.useState("");
    const [saved, setSaved] = React.useState(false);
    const [dragOver, setDragOver] = React.useState("");
    const [dragging, setDragging] = React.useState("");
    const [xscrape, setXscrape] = React.useState(null);
    const [xscrapeError, setXscrapeError] = React.useState("");
    const [xscrapeBusy, setXscrapeBusy] = React.useState(false);
    const [xscrapeNotice, setXscrapeNotice] = React.useState("");
    const [xscrapeSetupError, setXscrapeSetupError] = React.useState("");
    const [xscrapeDismissed, setXscrapeDismissed] = React.useState(false);
    const btn = {
      ...S.button, position: "static", right: "auto", bottom: "auto",
      zIndex: "auto", boxShadow: "none",
    };

    const load = async () => {
      setLoading(true);
      setError("");
      try {
        const results = await Promise.allSettled([
          runOperation({ mode: "scrapers_list" }),
          runOperation({ mode: "xscrape_status" }),
        ]);
        if (results[0].status !== "fulfilled") throw results[0].reason;
        const data = results[0].value;
        setScrapers((data && data.scrapers) || []);
        setPrimary((data && data.primary) || []);
        setSecondary((data && data.secondary) || []);
        setTertiary((data && data.tertiary) || []);
        setExcluded((data && data.exclude) || []);
        if (results[1].status === "fulfilled") {
          setXscrape(results[1].value || null);
          setXscrapeError("");
        } else {
          setXscrape(null);
          setXscrapeError(String(results[1].reason
            && results[1].reason.message || results[1].reason));
        }
        setXscrapeDismissed(false);
        setXscrapeNotice("");
        setXscrapeSetupError("");
        setSaved(false);
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        setLoading(false);
      }
    };
    React.useEffect(() => { load(); }, []);

    const setupXscrape = async (options) => {
      setXscrapeBusy(true);
      setXscrapeNotice("");
      setXscrapeSetupError("");
      try {
        const result = await runOperation({
          mode: "xscrape_setup", ...options,
        });
        const actions = (result && result.actions) || [];
        const errors = (result && result.errors) || [];
        if (result && result.status) setXscrape(result.status);
        let notice = actions.join(". ");
        if (result && result.job_id) {
          notice += (notice ? ". " : "")
            + "Stash is installing in the background; press Reload when the "
            + "job finishes to refresh the scraper list.";
        }
        if (notice) setXscrapeNotice(notice);
        if (errors.length) setXscrapeSetupError(errors.join(" "));
        // Keep the prompt closed unless the request itself failed.
        setXscrapeDismissed(errors.length === 0);
      } catch (exc) {
        setXscrapeSetupError(String(exc && exc.message || exc));
      } finally {
        setXscrapeBusy(false);
      }
    };

    const byId = new Map(scrapers.map((scraper) => [scraper.id, scraper]));
    const assigned = new Set([
      ...primary, ...secondary, ...tertiary, ...excluded]);
    const available = scrapers.map((scraper) => scraper.id)
      .filter((id) => !assigned.has(id));
    const needle = query.trim().toLowerCase();
    const shownAvailable = needle ? available.filter((id) => {
      const scraper = byId.get(id) || {};
      return `${scraper.name || ""} ${id} ${scraper.directory || ""}`
        .toLowerCase().includes(needle);
    }) : available;

    const move = (id, target) => {
      if (!id) return;
      setPrimary((prev) => target === "primary"
        ? (prev.includes(id) ? prev : [...prev, id])
        : prev.filter((value) => value !== id));
      setSecondary((prev) => target === "secondary"
        ? (prev.includes(id) ? prev : [...prev, id])
        : prev.filter((value) => value !== id));
      setTertiary((prev) => target === "tertiary"
        ? (prev.includes(id) ? prev : [...prev, id])
        : prev.filter((value) => value !== id));
      setExcluded((prev) => target === "exclude"
        ? (prev.includes(id) ? prev : [...prev, id])
        : prev.filter((value) => value !== id));
      setSaved(false);
    };

    const startDrag = (id) => (event) => {
      event.dataTransfer.setData("text/plain", id);
      event.dataTransfer.effectAllowed = "move";
      setDragging(id);
    };
    const dropOn = (target) => (event) => {
      event.preventDefault();
      const id = event.dataTransfer.getData("text/plain") || dragging;
      move(id, target);
      setDragging("");
      setDragOver("");
    };
    const dragProps = (target) => ({
      onDragOver: (event) => {
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
        if (dragOver !== target) setDragOver(target);
      },
      onDragLeave: () => setDragOver(
        (current) => (current === target ? "" : current)),
      onDrop: dropOn(target),
    });

    const label = (id) => {
      const scraper = byId.get(id) || {};
      const name = scraper.name || id;
      return name && name.toLowerCase() !== String(id).toLowerCase()
        ? `${name} (${id})` : id;
    };

    const item = (id) => h("div", {
      key: id,
      draggable: true,
      onDragStart: startDrag(id),
      style: {
        padding: "6px 8px", marginBottom: "4px", borderRadius: "8px",
        border: `1px solid ${COLORS.line}`, background: COLORS.panel,
        cursor: "grab", fontSize: "12px",
      },
    },
      h("div", { style: { fontWeight: 600 } }, label(id)),
      (byId.get(id) || {}).directory && h("div", {
        style: { ...S.muted, fontSize: "10px" },
      }, byId.get(id).directory));

    const column = (title, ids, target, hint) => h("div", {
      ...dragProps(target),
      style: {
        flex: "1 1 220px", minWidth: "200px", minHeight: "160px",
        background: COLORS.bg, borderRadius: "10px", padding: "10px",
        border: `1px solid ${dragOver === target ? COLORS.accent : COLORS.line}`,
      },
    },
      h("div", { style: { fontWeight: 700, marginBottom: "6px" } },
        `${title} (${ids.length})`),
      hint && h("div", {
        style: { ...S.muted, fontSize: "11px", marginBottom: "8px" },
      }, hint),
      ids.length === 0 && h("div", { style: S.muted }, "Drop scrapers here."),
      ids.map(item));

    const save = async () => {
      setSaving(true);
      setError("");
      setSaved(false);
      try {
        await runOperation({
          mode: "priority_save",
          primary: primary, secondary: secondary,
          tertiary: tertiary, exclude: excluded,
        });
        const data = await runOperation({ mode: "scrapers_list" });
        setScrapers((data && data.scrapers) || []);
        setPrimary((data && data.primary) || []);
        setSecondary((data && data.secondary) || []);
        setTertiary((data && data.tertiary) || []);
        setExcluded((data && data.exclude) || []);
        setSaved(true);
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        setSaving(false);
      }
    };

    return h("section", {
      style: {
        background: COLORS.panel, border: `1px solid ${COLORS.line}`,
        borderRadius: "10px", padding: "14px", marginBottom: "16px",
      },
    },
      h("div", {
        style: { display: "flex", alignItems: "center", gap: "8px",
          flexWrap: "wrap", marginBottom: "10px" },
      },
        h("div", { style: { fontWeight: 700 } }, "Scraper Phases"),
        h("div", { style: S.muted },
          "Drag scrapers between the 1st, 2nd, 3rd and 4th Pass columns "
          + "(or Don't try), then Save."),
        h("div", { style: { marginLeft: "auto", display: "flex", gap: "6px" } },
          h("button", {
            type: "button", style: btn, disabled: loading || saving,
            onClick: load,
          }, loading ? "Loading…" : "Reload"),
          h("button", {
            type: "button",
            style: saving ? { ...S.primary, opacity: 0.7 } : S.primary,
            disabled: loading || saving,
            onClick: save,
          }, saving ? "Saving…" : "Save"))),
      error && h("div", { style: { ...S.error, marginBottom: "8px" } }, error),
      saved && h("div", { style: { ...S.ok, marginBottom: "8px" } }, "Saved."),
      h(XScrapeSetupCard, {
        status: xscrape,
        error: xscrapeError,
        busy: xscrapeBusy,
        notice: xscrapeNotice,
        setupError: xscrapeSetupError,
        dismissed: xscrapeDismissed,
        onSetup: setupXscrape,
        onDismiss: (value) => setXscrapeDismissed(Boolean(value)),
        onReload: load,
      }),
      h("div", {
        style: {
          background: COLORS.bg, border: `1px solid ${COLORS.line}`,
          borderRadius: "8px", padding: "10px 12px", marginBottom: "10px",
          fontSize: "12px", lineHeight: 1.5,
        },
      },
        h("div", { style: { fontWeight: 700, marginBottom: "4px" } },
          "How the tiers work"),
        h("div", { style: S.muted },
          "A scraper matched from the filename or URL always runs first. "
          + "A normal scan then runs the 1st Pass column only; the later "
          + "passes run only when you ask for them with Next Scrape Phase "
          + "(or a Deep Scan):"),
        h("ul", { style: { margin: "6px 0 0", paddingLeft: "18px" } },
          h("li", null, h("b", null, "1st Pass"),
            " — lookup sites run by a normal scan when the source is unknown."),
          h("li", null, h("b", null, "2nd Pass"),
            " — never runs automatically; press Next Scrape Phase to try it."),
          h("li", null, h("b", null, "3rd Pass"),
            " — the xscrape collection; runs on the following scrape pass."),
          h("li", null, h("b", null, "4th Pass"),
            " — every other installed scraper; used by Next Scrape Phase and "
            + "as a last resort."),
          h("li", null, h("b", null, "Don't try"),
            " — never runs, even when its site matches the filename.")),
        h("div", { style: { ...S.muted, marginTop: "6px" } },
          "The 2nd Pass does not run on its own. Drag scrapers between "
          + "columns, then Save. The order applies to the next scan or "
          + "preview; nothing is written to scene metadata.")),
      h("input", {
        type: "text", value: query, placeholder: "Filter the 4th Pass…",
        onChange: (event) => setQuery(event.target.value),
        style: {
          width: "100%", boxSizing: "border-box", padding: "7px 9px",
          marginBottom: "10px", borderRadius: "8px",
          border: `1px solid ${COLORS.line}`, background: COLORS.bg,
          color: COLORS.text, font: "13px/1.2 system-ui, sans-serif",
        },
      }),
      h("div", { style: { display: "flex", gap: "10px", flexWrap: "wrap" } },
        column("1st Pass", primary, "primary",
          "Tried first when the source is unknown."),
        column("2nd Pass", secondary, "secondary",
          "Tried after the 1st Pass."),
        column("3rd Pass", tertiary, "tertiary",
          "Defaults to the xscrape collection; tried after the 2nd Pass."),
        column("4th Pass", shownAvailable, "rest",
          "Everything else installed. Drag here to deprioritise."),
        column("Don't try", excluded, "exclude",
          "Never run these scrapers, even for source matches.")),
      h("div", { style: { ...S.muted, fontSize: "11px", marginTop: "8px" } },
        "Saved to scraper-settings.json and used by the next scan or preview."));
  }

  function BulkPage() {
    const sceneIdFromHash = () => {
      const match = String(window.location.hash || "")
        .match(/(?:^#|&)scene=([^&]+)/);
      if (!match) return null;
      try {
        return decodeURIComponent(match[1]);
      } catch (_) {
        return match[1];
      }
    };
    const replaceSceneHash = (sceneId) => {
      const nextHash = sceneId
        ? `#scene=${encodeURIComponent(String(sceneId))}` : "";
      if (window.location.hash === nextHash) return;
      const base = window.location.pathname + window.location.search;
      try {
        window.history.replaceState(null, "", base + nextHash);
      } catch (_) {
        // A restricted iframe may not allow history updates.
      }
    };
    const [state, setState] = React.useState(null);
    const [error, setError] = React.useState("");
    const savedForm = React.useMemo(() => {
      try {
        return JSON.parse(localStorage.getItem("scrape-orchestrator:form") || "{}");
      } catch (_) {
        return {};
      }
    }, []);
    const [scope, setScope] = React.useState(savedForm.scope || "unorganized");
    const [folder, setFolder] = React.useState(savedForm.folder || "");
    const [limit, setLimit] = React.useState(Number(savedForm.limit) || 50);
    const [deepScan, setDeepScan] = React.useState(Boolean(savedForm.deepScan));
    const [ignoreExistingMetadata, setIgnoreExistingMetadata] = React.useState(Boolean(savedForm.ignoreExistingMetadata));
    const [filenameOnly, setFilenameOnly] = React.useState(Boolean(savedForm.filenameOnly));
    const [stopping, setStopping] = React.useState(false);
    const [index, setIndex] = React.useState(0);
    const [current, setCurrent] = React.useState(null);
    const [selected, setSelected] = React.useState(0);
    const [candidateQuery, setCandidateQuery] = React.useState("");
    const [candidatePage, setCandidatePage] = React.useState(0);
    const [rows, setRows] = React.useState([]);
    const [markOrganized, setMarkOrganized] = React.useState(false);
    const queueBootRef = React.useRef(false);
    const queueStartRef = React.useRef(0);
    const queueRetryTimer = React.useRef(null);
    const [deleteOpen, setDeleteOpen] = React.useState(false);
    const [deleteFile, setDeleteFile] = React.useState(false);
    const [deleteGenerated, setDeleteGenerated] = React.useState(false);
    const [deleting, setDeleting] = React.useState(false);
    const [deletingId, setDeletingId] = React.useState("");
    const [deleteError, setDeleteError] = React.useState("");
    const [clearing, setClearing] = React.useState(false);
    const [keeping, setKeeping] = React.useState(false);
    const [applying, setApplying] = React.useState(false);
    const [applyingLabel, setApplyingLabel] = React.useState("");
    const [ignoring, setIgnoring] = React.useState(false);
    const [returning, setReturning] = React.useState(false);
    const [undoingId, setUndoingId] = React.useState("");
    const [resetting, setResetting] = React.useState(false);
    const mutationInFlightRef = React.useRef(false);
    const [copiedFilename, setCopiedFilename] = React.useState(false);
    const [view, setView] = React.useState("review");
    const [searchQuery, setSearchQuery] = React.useState("");
    const [candidateImage, setCandidateImage] = React.useState("");
    const [thumbRefresh, setThumbRefresh] = React.useState(0);
    const [currentThumbUrl, setCurrentThumbUrl] = React.useState("");
    const [takingThumb, setTakingThumb] = React.useState(false);
    const [thumbPending, setThumbPending] = React.useState(false);
    const [thumbJobStatus, setThumbJobStatus] = React.useState("");
    const [coverChoice, setCoverChoice] = React.useState("current");
    const [excludedPerformers, setExcludedPerformers] = React.useState([]);
    const [excludedTags, setExcludedTags] = React.useState([]);
    const [deletePerformers, setDeletePerformers] = React.useState([]);
    const [deleteTags, setDeleteTags] = React.useState([]);
    const [deleteUrls, setDeleteUrls] = React.useState([]);
    const [extraPerformers, setExtraPerformers] = React.useState([]);
    const [extraTags, setExtraTags] = React.useState([]);
    const [extraUrls, setExtraUrls] = React.useState([]);
    // Whether a manually typed tag already exists in Stash; keyed by the
    // lower-cased name so its pill can show MATCH / will create like the
    // scraper's own tag matches.
    const [extraTagChecks, setExtraTagChecks] = React.useState({});
    const [manualValues, setManualValues] = React.useState({});
    const [openEditors, setOpenEditors] = React.useState({});
    // Current-side edits.  Every current field is editable; Keep Current
    // applies these values as if they came from a scraper (nothing is scraped).
    // Values are shown read-only until the reviewer presses the edit button
    // beside the field, matching the Proposed column's edit controls.
    const [currentEdits, setCurrentEdits] = React.useState({});
    const [openCurrentEditors, setOpenCurrentEditors] = React.useState({});
    const [extraPerformerInput, setExtraPerformerInput] = React.useState("");
    const [extraTagInput, setExtraTagInput] = React.useState("");
    const [extraUrlInput, setExtraUrlInput] = React.useState("");
    // Values added from the Current column's + control. They are additions to
    // the result (sent as extra_*/) but are also shown on the Current side, so
    // the reviewer sees them where they added them.
    const [currentPerformerAdds, setCurrentPerformerAdds] = React.useState([]);
    const [currentTagAdds, setCurrentTagAdds] = React.useState([]);
    const [currentPerformerInput, setCurrentPerformerInput] = React.useState("");
    const [currentTagInput, setCurrentTagInput] = React.useState("");
    // Studio is a single editable text field; its Stash lookup (MATCH /
    // WILL CREATE) is refreshed as the reviewer types.
    const [studioText, setStudioText] = React.useState("");
    const [studioCheck, setStudioCheck] = React.useState(null);
    const imageCache = React.useRef({});
    const thumbnailPoll = React.useRef(null);
    const pendingDeepenRef = React.useRef(null);
    const pendingDeepenActiveRef = React.useRef(false);
    const pendingApplyRef = React.useRef(null);
    const pendingApplyActiveRef = React.useRef(false);

    React.useEffect(() => {
      try {
        localStorage.setItem("scrape-orchestrator:form", JSON.stringify({
          scope, folder, limit, deepScan, ignoreExistingMetadata, filenameOnly,
        }));
      } catch (_) {
        // localStorage can be unavailable in private/sandboxed contexts.
      }
    }, [scope, folder, limit, deepScan, ignoreExistingMetadata, filenameOnly]);

    const refreshQueueRef = React.useRef(Promise.resolve());
    const lastStatusRef = React.useRef("");
    // Serialize refreshes so an action that awaits refresh always gets a
    // request issued after its mutation, even when the status poll was in
    // flight at click time.
    const refresh = () => {
      const run = async () => {
        try {
          const data = await runOperation({ mode: "scan_status" });
          const next = data || { status: "none", items: [] };
          // Only update React state when the status payload really changed.
          // Polling with an identical payload used to re-render the entire
          // page every few seconds.
          const serialized = JSON.stringify(next);
          if (serialized !== lastStatusRef.current) {
            lastStatusRef.current = serialized;
            setState(next);
          }
          return data;
        } catch (exc) {
          setError(String(exc && exc.message || exc));
          return null;
        }
      };
      const pending = refreshQueueRef.current.catch(() => null).then(run);
      refreshQueueRef.current = pending;
      return pending;
    };

    React.useEffect(() => {
      refresh();
      const timer = setInterval(() => {
        if (!document.hidden) refresh();
      }, 5000);
      const onVisible = () => {
        if (!document.hidden) refresh();
      };
      document.addEventListener("visibilitychange", onVisible);
      return () => {
        clearInterval(timer);
        document.removeEventListener("visibilitychange", onVisible);
        if (queueRetryTimer.current) {
          clearTimeout(queueRetryTimer.current);
        }
      };
    }, []);

    React.useEffect(() => {
      if (!state || (state.status !== "running"
                     && state.status !== "stopping")) {
        setStopping(false);
      }
    }, [state && state.status]);

    const applyJobs = (state && state.queue) || [];
    const pendingJobs = applyJobs.filter((job) =>
      job.status === "queued" || job.status === "applying");
    const pending = (state && state.items) || [];
    const deletedItems = pending.filter((entry) => entry.status === "deleted");
    const reviewableItems = pending.filter(
      (entry) => entry.status !== "deleted");
    const completedItems = pending.filter((entry) =>
      entry.status === "applied" || entry.status === "ignored");
    const appliedCount = completedItems.filter(
      (entry) => entry.status === "applied" && !entry.kept).length;
    const keptCount = completedItems.filter(
      (entry) => entry.status === "applied" && entry.kept).length;
    const ignoredCount = completedItems.filter(
      (entry) => entry.status === "ignored").length;
    const deletedCount = deletedItems.length;
    // The Current Queue lists every scene the scan is dealing with straight
    // away — action "First Scrape", status "pending" until its results are
    // ready — and keeps one row per scene that updates in place through
    // scrape, apply, keep and ignore.  Rows sit in queue order: jobs the
    // worker still has to run first (in queue order), then the rest of the
    // review list in review order, then finished rows newest first.
    const queueRows = (() => {
      const rows = new Map();
      const sceneKey = (sceneId) => `scene-${sceneId}`;
      const reviewOrder = new Map();
      pending.forEach((entry, pos) => {
        const sceneId = String(entry.id);
        reviewOrder.set(sceneId, pos);
        const applied = entry.status === "applied";
        const ignored = entry.status === "ignored";
        const deleted = entry.status === "deleted";
        const preview = entry.preview && typeof entry.preview === "object"
          ? entry.preview : {};
        const searchUrl = String(
          entry.search_url || preview.source_url || "").trim();
        const searchTitle = String(entry.search_title || preview.source_title
          || entry.title || "").trim();
        rows.set(sceneId, {
          key: sceneKey(sceneId), sceneId,
          action: applied ? (entry.kept ? "Updated" : "Apply")
            : ignored ? "Ignore" : deleted ? "Delete" : "First Scrape",
          status: applied ? (entry.kept ? "Kept" : "Applied")
            : ignored ? "Ignored" : deleted ? "Deleted" : "pending",
          active: false, done: applied || ignored || deleted,
          error: "",
          filename: entry.file || entry.title || `scene ${sceneId}`,
          searchTerm: searchUrl || searchTitle,
          searchIsUrl: Boolean(searchUrl),
          sceneTitle: String(entry.title
            || (preview.scene || {}).title || "").trim(),
          entry, job: null,
        });
      });
      const jobRow = (job) => {
        const sceneId = String(job.sceneId || "");
        if (!sceneId) return null;
        const payload = job.payload || {};
        const jobSearchUrl = String(payload.search_url || "").trim();
        const jobSearchTitle = String(
          payload.search_title || payload.title || "").trim();
        const base = rows.get(sceneId) || {
          key: sceneKey(sceneId), sceneId,
          action: "First Scrape", status: "pending", active: false,
          done: false,
          error: "", filename: job.label || `scene ${sceneId}`,
          searchTerm: jobSearchUrl || jobSearchTitle,
          searchIsUrl: Boolean(jobSearchUrl),
          sceneTitle: "",
          entry: null, job: null,
        };
        // A deleted scene wins over any job: the action and status both say
        // Delete, with no Retry/Go to item.
        if (base.entry && base.entry.status === "deleted") {
          return {
            ...base, action: "Delete", status: "Deleted",
            active: false, done: true, error: "", job,
          };
        }
        // A queued scrape can be a Deep search by URL or by title string, or
        // a generic Next Scrape Phase. The action names the automated phase it is
        // running ("Scrape 2/4"); the status shows progress within that pass.
        const isDig = job.type === "deepen";
        const digKind = payload.search_url ? "Scrape URL"
          : payload.search_title ? "Scrape Title" : "Scrape Phase";
        const running = job.status === "applying";
        const total = Number(job.dig_total) || 0;
        const stage = String(job.dig_stage || "");
        const phaseNumber = Number(job.dig_phase)
          || Number(payload.dig_phase) || 0;
        const phaseTotal = Number(job.dig_phases)
          || Number(payload.dig_phases) || 0;
        const digAction = phaseNumber && phaseTotal
          ? `Scrape ${phaseNumber}/${phaseTotal}`
          : running && total > 0
            ? `Scrape ${Number(job.dig_done) || 0}/${total}` : digKind;
        const action = isDig ? digAction
          : payload.keep_as_is ? "Updated" : "Apply";
        let status;
        if (job.status === "error") {
          status = "Failed";
        } else if (base.entry && base.entry.status === "applied") {
          status = base.entry.kept ? "Kept" : "Applied";
        } else if (base.entry && base.entry.status === "ignored") {
          status = "Ignored";
        } else if (running) {
          // Progress through the running pass: "Scrape 1/4 Item 3/7" means
          // phase 1 of 4, scraper 3 of 7 within that phase. Once the scrapers
          // are done, candidate annotation reports "Sorting x/y" instead of a
          // frozen "Item N/N".
          const phaseLabel = phaseNumber && phaseTotal
            ? `Scrape ${phaseNumber}/${phaseTotal}` : "";
          status = isDig
            ? (stage === "sorting" && total > 0
                ? `Sorting ${Number(job.dig_done) || 0}/${total}`
                : total > 0
                  ? `${phaseLabel ? `${phaseLabel} ` : ""}`
                    + `Item ${Number(job.dig_done) || 0}/${total}`
                  : (phaseLabel || "Scraping"))
            : "Applying";
        } else if (job.status === "done") {
          // A finished scrape leaves the scene ready to review.
          status = isDig ? "ready" : "Done";
        } else {
          // Queued: waiting for the worker, nothing has run yet.
          status = "pending";
        }
        return {
          ...base, action, status,
          active: running || job.status === "queued",
          done: status === "Applied" || status === "Kept"
            || status === "Ignored" || status === "Deleted",
          error: job.error || "", warnings: job.warnings || [], job,
          searchTerm: jobSearchUrl || jobSearchTitle || base.searchTerm || "",
          searchIsUrl: Boolean(jobSearchUrl)
            || (!jobSearchTitle && Boolean(base.searchIsUrl)),
          filename: base.entry
            ? base.entry.file || base.entry.title || base.filename
            : base.filename,
        };
      };
      // Jobs are appended to the queue, so iterating forwards means the
      // latest job for a scene is the one that wins.
      applyJobs.forEach((job) => {
        const row = jobRow(job);
        if (row) rows.set(row.sceneId, row);
      });
      // While the delete request is in flight the row says so immediately.
      if (deletingId) {
        const row = rows.get(String(deletingId));
        if (row) {
          rows.set(String(deletingId), {
            ...row, action: "Delete", status: "Deleting",
            active: true, done: false, error: "",
          });
        }
      }
      const all = Array.from(rows.values());
      const queuedRank = new Map();
      applyJobs.forEach((job, pos) => {
        if (job.status === "queued" || job.status === "applying") {
          queuedRank.set(String(job.sceneId || ""), pos);
        }
      });
      const rank = (sceneId) => (
        queuedRank.has(sceneId) ? queuedRank.get(sceneId)
          : reviewOrder.has(sceneId) ? reviewOrder.get(sceneId) + 1e6
            : 2e6);
      const activeRows = all.filter((row) => !row.done)
        .sort((a, b) => rank(a.sceneId) - rank(b.sceneId));
      const doneRows = all.filter((row) => row.done)
        .sort((a, b) => rank(b.sceneId) - rank(a.sceneId));
      return activeRows.concat(doneRows);
    })();
    const [historyFilter, setHistoryFilter] = React.useState("all");
    const [historyQuery, setHistoryQuery] = React.useState("");
    const pendingQueueCount = queueRows.filter((row) => !row.done).length;
    const filteredHistory = queueRows.filter((row) => {
      if (historyFilter === "pending" && row.done) return false;
      if (historyFilter === "applied" && row.status !== "Applied") return false;
      if (historyFilter === "kept" && row.status !== "Kept") return false;
      if (historyFilter === "ignored" && row.status !== "Ignored") return false;
      if (historyFilter === "deleted" && row.status !== "Deleted") return false;
      const query = historyQuery.trim().toLowerCase();
      if (!query) return true;
      return [row.filename, row.searchTerm, row.sceneTitle]
        .some((value) => String(value || "").toLowerCase().includes(query));
    });
    const visibleItems = pending.filter(
      (entry) => entry.status !== "deleted");
    const item = visibleItems[index] || null;
    const itemApplied = Boolean(item && item.status === "applied");
    // Both a real apply and a Keep Current pass mark the item applied. Each gets
    // a Return to review action so a kept scene can be re-reviewed exactly
    // like an applied one, while its DONE · KEPT label stays its own.
    const alreadyApplied = itemApplied;
    const currentJob = item && applyJobs.find((job) =>
      job.type === "apply"
      && String(job.sceneId) === String(item.id)
      && (job.status === "queued" || job.status === "applying"));
    const currentDeepenJob = item && applyJobs.find((job) =>
      job.type === "deepen"
      && String(job.sceneId) === String(item.id)
      && (job.status === "queued" || job.status === "applying"));
    // While a scene is queued or being applied/scraped, or a foreground
    // action is in flight, the preview panel is read-only: no Apply, Ignore,
    // Delete, Clear, thumbnail or search actions.
    const actionsLocked = Boolean(currentJob || currentDeepenJob || applying
      || keeping || clearing || ignoring || returning || deleting);
    // What the running/queued job for this scene is doing. Shown as a pill in
    // the heading (beside the title) and again beside the action buttons,
    // which stay disabled until the job finishes.
    const activeJob = currentJob || currentDeepenJob || null;
    const jobActionLabel = !activeJob ? "" : (
      activeJob.type === "deepen"
        ? (activeJob.status === "applying" ? "Scraping…" : "Scrape queued")
        : (activeJob.status === "applying" ? "Applying…" : "Apply queued"));
    const jobActionPill = () => activeJob && h("span", {
      title: activeJob.status === "applying"
        ? `${jobActionLabel} this scene — actions are disabled until it finishes`
        : `${jobActionLabel} for this scene — actions are disabled until it runs`,
      "aria-live": "polite",
      style: {
        display: "inline-flex", alignItems: "center",
        padding: "2px 9px", borderRadius: "999px",
        border: `1px solid ${activeJob.status === "applying"
          ? COLORS.warn : COLORS.line}`,
        color: activeJob.status === "applying" ? COLORS.warn : COLORS.muted,
        fontSize: "10px", fontWeight: 700, lineHeight: 1.2,
        whiteSpace: "nowrap",
      },
    }, jobActionLabel);
    const currentSceneIdRef = React.useRef(null);
    currentSceneIdRef.current = item ? String(item.id) : null;
    const viewedIdRef = React.useRef(sceneIdFromHash());
    // Keep the URL fragment pinned to the scene currently on screen, whichever
    // tab is open, so a refresh always returns to the same review entry.
    React.useEffect(() => {
      if (!item) return;
      viewedIdRef.current = String(item.id);
      replaceSceneHash(item.id);
    }, [item && item.id]);
    const goToIndex = (nextIndex) => {
      if (!visibleItems.length) return;
      const bounded = Math.max(0, Math.min(nextIndex, visibleItems.length - 1));
      const entry = visibleItems[bounded];
      viewedIdRef.current = entry ? String(entry.id) : null;
      setIndex(bounded);
      replaceSceneHash(entry ? entry.id : null);
    };
    const isActionedItem = (entry) => Boolean(entry)
      && (entry.status === "applied"
        || entry.status === "ignored"
        || entry.status === "kept"
        || entry.kept
        || applyJobs.some((job) =>
          String(job.sceneId) === String(entry.id)
          && (job.status === "queued" || job.status === "applying")));
    // Next (to action) always targets the first scene in the queue that still
    // awaits attention, not merely the next one after the current position.
    const firstUnactionedIndex = visibleItems.findIndex(
      (entry) => !isActionedItem(entry));
    const canGoToFirstAction = firstUnactionedIndex >= 0
      && firstUnactionedIndex !== index;
    const isLastItem = visibleItems.length > 0 && index >= visibleItems.length - 1;
    // A queued dig leaves its scene in the review list while it runs, so the
    // reviewer moves on to the next item that still needs action — or back to
    // the previous one when nothing after this entry is left to action.
    const nextReadyIndex = () => {
      for (let pos = index + 1; pos < visibleItems.length; pos += 1) {
        if (!isActionedItem(visibleItems[pos])) return pos;
      }
      for (let pos = index - 1; pos >= 0; pos -= 1) {
        if (!isActionedItem(visibleItems[pos])) return pos;
      }
      return null;
    };
    const scrollToTopOfPage = () => {
      window.scrollTo({ top: 0, behavior: "smooth" });
    };
    // Reviewed items stay in the list, so advance explicitly after an action.
    // When nothing else is waiting (every remaining scene is queued, applied
    // or kept), scroll back to the top so the First/Prev/Next/Next (to action)
    // buttons stay in view while the user waits for the next action.
    const advanceToNextAction = () => {
      const nextIndex = nextReadyIndex();
      if (nextIndex !== null) {
        goToIndex(nextIndex);
      } else {
        scrollToTopOfPage();
      }
    };
    const scanBusy = Boolean(
      state && (state.status === "running" || state.status === "stopping"))
      || applyJobs.some((job) => job.type === "scan"
        && (job.status === "queued" || job.status === "applying"));
    // Once nothing is left to action, follow the queue instead of leaving the
    // reviewer parked on a finished item. The review panel collapses and waits
    // on the first queued/running action; it opens again when the user moves.
    const nothingToAction = firstUnactionedIndex < 0;
    const activeQueueJobs = applyJobs.filter((job) =>
      job.status === "queued" || job.status === "applying");
    const monitorJob = (() => {
      const inList = activeQueueJobs.filter((job) =>
        visibleItems.some((entry) => String(entry.id) === String(job.sceneId)));
      return inList.find((job) => job.status === "applying")
        || inList[0] || null;
    })();
    const monitorKey = monitorJob
      ? `${monitorJob.sceneId}:${monitorJob.key || monitorJob.queued_at || ""}`
      : null;
    const monitorIsSelected = Boolean(nothingToAction && monitorJob && item
      && String(monitorJob.sceneId) === String(item.id));
    const monitorRunning = Boolean(
      monitorJob && monitorJob.status === "applying");
    const monitorPhase = Number(monitorJob && (monitorJob.dig_phase
      || (monitorJob.payload || {}).dig_phase)) || 0;
    const monitorPhases = Number(monitorJob && (monitorJob.dig_phases
      || (monitorJob.payload || {}).dig_phases)) || 0;
    const monitorAction = !monitorJob ? "" : monitorJob.type === "deepen"
      ? (monitorPhase && monitorPhases
        ? `Scrape ${monitorPhase}/${monitorPhases}` : "Scrape")
      : ((monitorJob.payload || {}).keep_as_is ? "Keep Current" : "Apply");
    const monitorMessage = monitorIsSelected
      ? `${monitorAction} is ${monitorRunning ? "running" : "queued"}, `
        + "item will load when complete."
      : "";
    const collapseReview = Boolean(monitorIsSelected && monitorMessage);
    const queueIdle = activeQueueJobs.length === 0 && !scanBusy;
    const everythingDone = Boolean(nothingToAction && queueIdle
      && visibleItems.length > 0);

    const visibleItemsKey = visibleItems.map((entry) => entry.id).join(",");
    React.useEffect(() => {
      if (!visibleItems.length) {
        // The first render has no scan_status data yet. Keep the scene id from
        // the URL so the list can jump to it once the items arrive.
        if (state === null) return;
        setIndex(0);
        viewedIdRef.current = null;
        return;
      }
      const viewedId = viewedIdRef.current;
      if (viewedId) {
        const pos = visibleItems.findIndex(
          (entry) => String(entry.id) === viewedId);
        if (pos >= 0) {
          if (pos !== index) setIndex(pos);
          return;
        }
      }
      const nextIndex = Math.min(index, visibleItems.length - 1);
      setIndex(nextIndex);
      const entry = visibleItems[nextIndex];
      viewedIdRef.current = entry ? String(entry.id) : null;
      replaceSceneHash(entry ? entry.id : null);
    }, [visibleItemsKey]);

    React.useEffect(() => {
      const onHashChange = () => {
        const sceneId = sceneIdFromHash();
        if (!sceneId) return;
        const pos = visibleItems.findIndex(
          (entry) => String(entry.id) === String(sceneId));
        if (pos < 0) return;
        viewedIdRef.current = String(sceneId);
        setIndex(pos);
      };
      window.addEventListener("hashchange", onHashChange);
      return () => window.removeEventListener("hashchange", onHashChange);
    }, [visibleItemsKey]);

    // Jump once to the first queued/running action when the queue becomes the
    // only thing left. Manual navigation afterwards is left alone.
    const monitorTargetRef = React.useRef(null);
    React.useEffect(() => {
      if (!nothingToAction || !monitorKey) {
        monitorTargetRef.current = null;
        return;
      }
      if (monitorTargetRef.current === monitorKey) return;
      monitorTargetRef.current = monitorKey;
      const pos = visibleItems.findIndex(
        (entry) => String(entry.id) === String(monitorJob.sceneId));
      if (pos >= 0 && pos !== index) goToIndex(pos);
    }, [nothingToAction, monitorKey, visibleItemsKey]);

    // The collapsed panel promised the item would load when the watched action
    // finished: do exactly that, once, for the scene being waited on.
    const waitingSceneRef = React.useRef(null);
    const waitingScene = collapseReview ? String(item.id) : null;
    React.useEffect(() => {
      const previous = waitingSceneRef.current;
      waitingSceneRef.current = waitingScene;
      if (!previous || waitingScene) return;
      if (String(currentSceneIdRef.current) !== previous) return;
      reloadReview(previous);
    }, [waitingScene]);

    React.useEffect(() => {
      if (thumbnailPoll.current) {
        thumbnailPoll.current();
        thumbnailPoll.current = null;
      }
      setCurrent(null);
      setRows([]);
      setSelected(0);
      setDeleteOpen(false);
      setDeleteError("");
      setSearchQuery(item
        ? filenameSearchText(item.file || item.title || "") : "");
      setCurrentThumbUrl("");
      setThumbPending(false);
      setThumbJobStatus("");
      setCandidateQuery("");
      setCandidatePage(0);
      setDeleteTags([]);
      setDeletePerformers([]);
      setDeleteUrls([]);
      setExcludedTags([]);
      setExcludedPerformers([]);
      setExtraPerformers([]);
      setExtraTags([]);
      setExtraUrls([]);
      setExtraTagChecks({});
      setManualValues({});
      setCurrentEdits({});
      setOpenCurrentEditors({});
      setOpenEditors({});
      setExtraPerformerInput("");
      setExtraTagInput("");
      setExtraUrlInput("");
      setCurrentPerformerAdds([]);
      setCurrentTagAdds([]);
      setCurrentPerformerInput("");
      setCurrentTagInput("");
      setStudioText("");
      setStudioCheck(null);
      if (!item) return;
      // The list is still moving to the scene id from the URL; wait for the
      // index to catch up instead of briefly loading the first item.
      const viewedId = viewedIdRef.current;
      if (viewedId && String(viewedId) !== String(item.id)) return;
      replaceSceneHash(item.id);
      let cancelled = false;
      runOperation({ mode: "review_get", scene_id: item.id }).then((data) => {
        if (cancelled) return;
        setCurrent(data);
        const preview = data.preview || {};
        const candidate = (preview.candidates || [])[0] || {};
        setRows(fieldRows(preview.scene || {}, candidate, true,
          Boolean(preview.filename_only && !preview.deepened)));
        // A screenshot job started just before a reload is still in flight:
        // keep checking so the new cover replaces the old one when it lands.
        if (preview.thumbnail_pending) startThumbnailPoll(item.id);
      }).catch((exc) => {
        if (!cancelled) setError(String(exc && exc.message || exc));
      });
      return () => { cancelled = true; };
    }, [item && item.id]);

    React.useEffect(() => () => {
      if (thumbnailPoll.current) {
        thumbnailPoll.current();
        thumbnailPoll.current = null;
      }
    }, []);

    const preview = current && (current.preview
      || { scene: {}, candidates: [], source_url: null });
    const candidate = preview && (preview.candidates || [])[selected];
    // Seed the editable Current column from the scene Stash actually has.
    // Editing these values and pressing Keep Current applies them like a
    // scraper result would apply its own.
    const currentScene = (preview && preview.scene) || null;
    React.useEffect(() => {
      if (!currentScene) return;
      const scene = currentScene;
      setCurrentEdits({
        title: String(scene.title || ""),
        code: String(scene.code || ""),
        date: String(scene.date || ""),
        details: String(scene.details || ""),
        studio: String((scene.studio && scene.studio.name) || ""),
      });
    }, [item && item.id, currentScene]);
    // Thumbnails and the big preview read the backend's uuencoded image cache
    // so a revisited scene does not re-download or re-scrape its images.
    const [cachedCandidateImages, rememberCandidateImage] =
      useCandidateImages(item && item.id, preview);

    // Studio is a single text field: prefill it from the selected candidate and
    // keep a live Stash lookup beside it (MATCH / WILL CREATE).
    const candidateStudioName = String(
      (candidate && candidate.studio && candidate.studio.name) || "").trim();
    const studioEdited = studioText.trim() !== candidateStudioName;
    React.useEffect(() => {
      setStudioText(candidateStudioName);
    }, [item && item.id, candidateStudioName]);
    React.useEffect(() => {
      const name = studioText.trim();
      if (!name) {
        setStudioCheck(null);
        return undefined;
      }
      let cancelled = false;
      const timer = setTimeout(() => {
        runOperation({ mode: "studio_check", name }).then((data) => {
          if (!cancelled) setStudioCheck(data || null);
        }).catch(() => {
          if (!cancelled) setStudioCheck(null);
        });
      }, 350);
      return () => { cancelled = true; clearTimeout(timer); };
    }, [studioText]);

    React.useEffect(() => {
      // Ticked by default: applying organises the scene unless the reviewer
      // unticks it (which triggers a confirmation prompt).
      setMarkOrganized(true);
    }, [item && item.id]);
    const CANDIDATES_PER_PAGE = 5;
    const allCandidates = (preview && preview.candidates) || [];
    const candidateNeedle = candidateQuery.trim().toLowerCase();
    const filteredCandidates = allCandidates
      .map((value, position) => ({ value, position }))
      .filter(({ value }) => !candidateNeedle
        || String(value.title || "").toLowerCase().includes(candidateNeedle));
    const candidatePageCount = Math.max(
      1, Math.ceil(filteredCandidates.length / CANDIDATES_PER_PAGE));
    const safeCandidatePage = Math.min(candidatePage, candidatePageCount - 1);
    const pageCandidates = filteredCandidates.slice(
      safeCandidatePage * CANDIDATES_PER_PAGE,
      safeCandidatePage * CANDIDATES_PER_PAGE + CANDIDATES_PER_PAGE);
    const externalUrl = candidate
      ? (candidate.source_url || (candidate.urls || [])[0] || preview.source_url)
      : preview && preview.source_url;
    const currentThumbSrc = currentThumbUrl
      || (preview && preview.scene && preview.scene.thumbnail)
      || `/scene/${item && item.id}/screenshot?v=${thumbRefresh}`;
    // A queued screenshot can sit behind Stash's single job slot for a while;
    // say so instead of silently leaving the old cover in place.
    const thumbnailPendingNote = thumbPending && h("div", {
      style: { ...S.muted, fontSize: "11px", marginTop: "2px",
        lineHeight: 1.3 },
    }, thumbJobStatus === "RUNNING"
      ? "Stash is generating the new thumbnail…"
      : "Thumbnail queued behind Stash jobs — waiting…");
    // Blank the image as soon as a regeneration starts so the reviewer can
    // see that something is happening.  The previous thumbnail comes back
    // automatically if the operation fails.
    const shownThumbSrc = takingThumb ? "" : currentThumbSrc;

    const showThumbnail = (imageUrl) => {
      if (!imageUrl) return;
      setCurrentThumbUrl(imageUrl);
      setThumbRefresh((value) => value + 1);
      setCurrent((previous) => {
        if (!previous || !previous.preview) return previous;
        const preview = { ...previous.preview };
        preview.scene = { ...(preview.scene || {}),
          thumbnail: imageUrl };
        return { ...previous, preview };
      });
    };

    const startThumbnailPoll = (sceneId) => {
      if (thumbnailPoll.current) {
        thumbnailPoll.current();
        thumbnailPoll.current = null;
      }
      setThumbPending(true);
      thumbnailPoll.current = pollSceneThumbnail(sceneId, (update) => {
        if (update.image) showThumbnail(update.image);
        setThumbJobStatus(String(update.job_status || ""));
        if (update.ready) {
          setThumbPending(false);
          setThumbJobStatus("");
          thumbnailPoll.current = null;
        }
      });
    };

    const takeThumbnail = async () => {
      if (!item || takingThumb) return;
      // While a job is already queued or running, clicking again just resumes
      // the status poll instead of stacking another screenshot job.
      if (thumbPending) {
        startThumbnailPoll(String(item.id));
        return;
      }
      if (thumbnailPoll.current) {
        thumbnailPoll.current();
        thumbnailPoll.current = null;
      }
      setTakingThumb(true);
      const sceneId = String(item.id);
      let stillGenerating = false;
      try {
        const data = await runOperation({
          mode: "generate_thumbnail", scene_id: sceneId,
        });
        const imageUrl = data && data.image;
        if (imageUrl) showThumbnail(imageUrl);
        // Stash builds the screenshot in a background job: keep checking until
        // the file lands, then swap in the cache-busted URL.
        stillGenerating = Boolean(data && data.ready === false);
        if (stillGenerating && data && data.job_status) {
          setThumbJobStatus(String(data.job_status));
        }
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        setTakingThumb(false);
        if (stillGenerating) startThumbnailPoll(sceneId);
      }
    };

    const reloadReview = async (sceneId) => {
      const isCurrent = () =>
        String(currentSceneIdRef.current) === String(sceneId);
      // A background dig can finish after the reviewer has moved on.  Its
      // result is already saved in scan-state; only refresh the active UI
      // when that scene is still the one being shown.
      if (!isCurrent()) return;
      try {
        const data = await runOperation({
          mode: "review_get", scene_id: String(sceneId),
        });
        if (!data || !isCurrent()) return;
        setCurrent(data);
        const stored = data.preview || {};
        const candidates = stored.candidates || [];
        const nextSelected = Math.min(
          selected, Math.max(0, candidates.length - 1));
        setSelected(nextSelected);
        setRows(fieldRows(stored.scene || {},
          candidates[nextSelected] || {}, true,
          Boolean(stored.filename_only && !stored.deepened)));
      } catch (_) {
        // The item may have been replaced by another operation.
      }
    };

    // A finished dig updates the stored phase in scan-state, but the review
    // pane deliberately keeps the candidates the reviewer is reading. Refresh
    // only the phase/counter fields so "Scrape N/M" and the Next Scrape Phase
    // button move on instead of appearing stuck at the phase that just ran.
    const refreshDigPhase = async (sceneId) => {
      const isCurrent = () =>
        String(currentSceneIdRef.current) === String(sceneId);
      if (!isCurrent()) return;
      try {
        const data = await runOperation({
          mode: "review_get", scene_id: String(sceneId),
        });
        const stored = (data && data.preview) || {};
        if (!isCurrent()) return;
        if (!stored.dig_phases && !stored.dig_phase) return;
        setCurrent((previous) => {
          if (!previous || !previous.preview) return previous;
          return {
            ...previous,
            preview: {
              ...previous.preview,
              dig_phase: stored.dig_phase,
              dig_phases: stored.dig_phases,
              dig_phase_name: stored.dig_phase_name,
              can_dig: stored.can_dig,
              tried_scrapers: stored.tried_scrapers,
              deepened: stored.deepened,
            },
          };
        });
      } catch (_) {
        // The item may have been replaced by another operation.
      }
    };

    // A failed apply is written to the apply history by the worker. Pull just
    // that record into the open pane so the error is visible without touching
    // the candidates or values the reviewer is reading.
    const refreshApplyHistory = async (sceneId) => {
      if (String(currentSceneIdRef.current) !== String(sceneId)) return;
      try {
        const data = await runOperation({
          mode: "apply_history", scene_id: String(sceneId), limit: 10,
        });
        const entries = (data && data.entries) || [];
        setCurrent((previous) => (previous
          ? { ...previous, apply_history: entries } : previous));
      } catch (_) {
        // The item may have been replaced by another operation.
      }
    };

    const historyKindLabel = (kind) => ({
      scan: "Scan",
      dig: "Scrape Phase",
      search: "Deep search",
      url: "URL deep search",
      "deep-search": "Deep search",
      "deep-url": "URL deep search",
    }[kind] || kind || "Pass");
    const historyEntries = (() => {
      const byId = new Map();
      ((preview && preview.deep_requests) || []).forEach((note, index) => {
        const key = String(note.id || note.ts || `note-${index}`);
        byId.set(key, { ...note });
      });
      ((preview && preview.history) || []).forEach((pass, index) => {
        const key = String(pass.id || pass.ts || `pass-${index}`);
        byId.set(key, { ...(byId.get(key) || {}), ...pass });
      });
      return Array.from(byId.values()).sort((left, right) =>
        String(right.ts || "").localeCompare(String(left.ts || "")));
    })();
    const historyBlock = h("div", {
      style: {
        marginTop: "18px", paddingTop: "14px",
        borderTop: `1px solid ${COLORS.line}`,
      },
    },
      h("div", { style: { fontWeight: 700, marginBottom: "8px" } },
        "Scraper history"),
      historyEntries.length === 0
        ? h("div", { style: S.muted }, "No scraper passes recorded yet.")
        : historyEntries.map((entry, index) => h("details", {
            key: entry.id || entry.ts || index,
            open: false,
            style: {
              border: `1px solid ${COLORS.line}`, borderRadius: "8px",
              padding: "8px 10px", marginBottom: "6px",
              background: COLORS.panel,
            },
          },
            h("summary", { style: { cursor: "pointer", fontWeight: 600 } },
              `${entry.ts || ""} · ${historyKindLabel(entry.kind)}`
                + (entry.tier ? ` · tier: ${tierLabel(entry.tier)}` : "")
                + ` · ${entry.status || "done"}`
                + ` · ${entry.candidates || 0} candidate(s)`,
              entry.search_title ? ` · ${entry.search_title}` : ""),
            h("div", { style: { marginTop: "6px", fontSize: "12px",
              overflowWrap: "anywhere" } },
              entry.search_title && h("div", null,
                "Searched for: ", entry.search_title),
              entry.search_url && h("div", null,
                "Source URL: ", h("a", {
                  href: entry.search_url, target: "_blank",
                  rel: "noopener noreferrer",
                  style: { color: COLORS.accent },
                }, entry.search_url)),
              h("div", { style: { marginTop: "4px" } },
                "Used: ",
                (entry.used_scrapers || []).length > 0
                  ? entry.used_scrapers.join(", ")
                  : entry.generic
                    ? "generic HTML parse (no matching scraper)"
                    : (entry.attempted_scrapers || []).length > 0
                      ? `${(entry.attempted_scrapers || []).join(", ")} (no results)`
                      : "no scraper result"),
              entry.replaced && h("div", { style: S.muted },
                entry.kind === "deep-url"
                  ? "Previous scraper results were replaced by this URL pass."
                  : "Previous scraper results were replaced by this pass."),
              ((entry.scrapers || []).length > 0)
                ? h("div", { style: { marginTop: "6px" } },
                    (entry.scrapers || []).map((scraper) => h("div", {
                      key: scraper.scraper || scraper.name,
                      style: { marginTop: "3px", ...S.muted },
                    },
                      `${scraper.scraper || scraper.name}`
                        + (scraper.name && scraper.name !== scraper.scraper
                          ? ` (${scraper.name})` : "")
                        + (scraper.tier ? ` · ${tierLabel(scraper.tier)}` : "")
                        + ` · ${scraper.results || 0} result(s)`
                        + (scraper.best_score
                          ? ` · best ${Number(scraper.best_score).toFixed(3)}`
                          : "")
                        + (scraper.error ? ` · ${scraper.error}` : ""))))
                : h("div", { style: { ...S.muted, marginTop: "6px" } },
                    "No per-scraper details recorded for this pass.")))));
    const applyHistoryEntries = (current && current.apply_history)
      || (preview && preview.apply_history) || [];
    const applyHistoryBlock = h(ApplyHistoryList, {
      entries: applyHistoryEntries,
    });
    React.useEffect(() => {
      const sceneId = pendingDeepenRef.current;
      if (!sceneId) return;
      const active = applyJobs.some((job) => job.type === "deepen"
        && String(job.sceneId) === sceneId
        && (job.status === "queued" || job.status === "applying"));
      if (active) {
        pendingDeepenActiveRef.current = true;
        return;
      }
      if (!pendingDeepenActiveRef.current) return;
      pendingDeepenActiveRef.current = false;
      pendingDeepenRef.current = null;
      // Update the queue data set only. The review pane keeps showing what the
      // reviewer is reading; it is never swapped underneath them when a
      // background pass finishes. The results load when they navigate to the
      // item (Next (to action), arrows, Go to item).
      refresh();
    }, [applyJobs.map((job) => `${job.key}:${job.status}`).join(",")]);

    // Advance the phase counter when a dig for the scene in the pane finishes,
    // even if it was queued from another tab or before the pane was reloaded.
    // The candidate/scene values stay untouched (see above); only the phase
    // fields move on so "Scrape N/M" does not look stuck on the pass it ran.
    const digPhaseSeenRef = React.useRef(new Set());
    React.useEffect(() => {
      if (!item) return;
      const sceneId = String(item.id);
      const done = applyJobs.filter((job) => job.type === "deepen"
        && String(job.sceneId) === sceneId && job.status === "done");
      const latest = done[done.length - 1];
      if (!latest) return;
      const key = String(latest.key || latest.queued_at || "");
      if (!key || digPhaseSeenRef.current.has(key)) return;
      digPhaseSeenRef.current.add(key);
      refreshDigPhase(sceneId);
    }, [applyJobs.map((job) => `${job.key}:${job.status}`).join(","),
        item && item.id]);

    // A queued apply that fails gets its error logged in apply history. Pull
    // the refreshed history into the pane when that job turns into an error so
    // the failure is visible without navigating away.
    const applyFailureSeenRef = React.useRef(new Set());
    React.useEffect(() => {
      if (!item) return;
      const sceneId = String(item.id);
      applyJobs.filter((job) => job.type === "apply"
        && String(job.sceneId) === sceneId && job.status === "error")
        .forEach((job) => {
          const key = String(job.key || "")
            + `:${job.finished_at || ""}:${job.error || ""}`;
          if (applyFailureSeenRef.current.has(key)) return;
          applyFailureSeenRef.current.add(key);
          refreshApplyHistory(sceneId);
        });
    }, [applyJobs.map((job) => `${job.key}:${job.status}:`
        + `${job.finished_at || ""}`).join(","),
        item && item.id]);

    // After a queued apply finishes, re-read the scene from Stash and replace
    // the stored "current" metadata (and write it into our stored preview), so
    // the review table shows what Stash now has instead of the pre-apply copy.
    React.useEffect(() => {
      const sceneId = pendingApplyRef.current;
      if (!sceneId) return;
      const active = applyJobs.some((job) => job.type === "apply"
        && String(job.sceneId) === sceneId
        && (job.status === "queued" || job.status === "applying"));
      if (active) {
        pendingApplyActiveRef.current = true;
        return;
      }
      if (!pendingApplyActiveRef.current) return;
      pendingApplyActiveRef.current = false;
      pendingApplyRef.current = null;
      // As with a finished dig, refresh the queue/metadata only. The active
      // pane is not reloaded while the reviewer is looking at it; revisiting
      // the item shows the values Stash now has.
      refresh();
    }, [applyJobs.map((job) => `${job.key}:${job.status}`).join(",")]);

    // A scene the scan has not reached yet has no preview. Do not poll for it:
    // swapping the pane from "waiting" to results while the reviewer is reading
    // is bad UX. The pane loads when they navigate to the item, or when they
    // press Check again.

    const alreadyOrganized = Boolean(
      preview && preview.scene && preview.scene.organized);
    // The Organised tick mirrors the scene's current state; only ticking it on
    // an unorganised scene counts as a change to apply.
    const hasReviewChanges = coverChoice === "scraper"
      || coverChoice === "none"
      || deleteTags.length > 0
      || deletePerformers.length > 0
      || deleteUrls.length > 0
      || rows.some((row) => row.checked && row.changed)
      || Object.keys(manualValues).length > 0
      || extraPerformers.length > 0
      || extraTags.length > 0
      || extraUrls.length > 0
      || studioEdited;
    const nothingToChange = Boolean(current) && !hasReviewChanges;
    const canMarkOrganized = Boolean(current) && !alreadyOrganized
      && !hasReviewChanges && !itemApplied;
    const canAdvance = Boolean(current) && !hasReviewChanges && alreadyOrganized;
    const digPhaseCount = Number(preview && preview.dig_phases) || 0;
    const digPhaseNumber = Math.max(
      digPhaseCount ? 1 : 0,
      Math.min(Number(preview && preview.dig_phase) || 1, digPhaseCount || 0));
    const digPhaseRaw = String((preview && preview.dig_phase_name) || "");
    const digPhaseName = digPhaseRaw ? tierLabel(digPhaseRaw) : "";
    const digPhaseLabel = digPhaseCount > 0
      ? `Scrape ${digPhaseNumber}/${digPhaseCount}`
        + (digPhaseName ? ` · ${digPhaseName}` : "") : "";
    const digPhaseTitle = digPhaseName
      ? `Next scrape phase: ${digPhaseName}`
      : "";
    // Only enable the button when there is a real next phase to run. Exhausted
    // previews report no phase name; keeping the control disabled stops the
    // reviewer queueing a scrape that cannot try anything new.
    const canDig = Boolean(preview) && preview.can_dig !== false
      && Boolean(preview.dig_phase_name);

    React.useEffect(() => {
      setCandidateImage("");
      // A filename-only review replaces the old metadata, so default to the
      // new scraped thumbnail instead of the existing scene cover.
      setCoverChoice(preview && preview.filename_only && !preview.deepened
        ? "scraper" : "current");
      if (!item || !candidate || !preview) return;
      const key = candidateImageKey(item.id, candidate);
      const cached = cachedCandidateImages[key] || imageCache.current[key];
      if (cached) {
        imageCache.current[key] = cached;
        setCandidateImage(cached);
        return;
      }
      let cancelled = false;
      let probe = null;
      const show = (src) => {
        if (cancelled || !src) return;
        imageCache.current[key] = src;
        rememberCandidateImage(key, src);
        setCandidateImage(src);
      };
      // Last resort: let the browser load the preview's stored image URL
      // directly (it may work even when the plugin cannot reach the site).
      const probeDirect = () => {
        if (cancelled) return;
        const direct = String(candidate.image || "");
        if (!/^(https?:|data:)/i.test(direct)) return;
        probe = new Image();
        probe.onload = () => show(direct);
        probe.onerror = () => {};
        probe.src = direct;
      };
      // Ask the backend first: it serves the cached data URL, or downloads and
      // caches the stored image URL, and only falls back to a scraper run.
      runOperation({
        mode: "candidate_image",
        ...candidateImageRequest(item.id, candidate, preview),
      }).then((data) => {
        if (cancelled) return;
        const src = data && data.image;
        if (src) show(src);
        else probeDirect();
      }).catch(() => probeDirect());
      return () => {
        cancelled = true;
        if (probe) {
          probe.onload = null;
          probe.onerror = null;
        }
      };
    }, [item && item.id, candidate && candidate.scraper,
        candidate && candidate.image,
        candidate && candidate.source_url,
        preview && preview.source_url]);

    const choose = (nextIndex) => {
      setSelected(nextIndex);
      if (preview) {
        setRows(fieldRows(preview.scene || {},
          (preview.candidates || [])[nextIndex] || {},
          true,
          Boolean(preview.filename_only && !preview.deepened)));
      }
    };

    const filterCandidates = (value) => {
      setCandidateQuery(value);
      setCandidatePage(0);
      const needle = value.trim().toLowerCase();
      if (!needle) return;
      const matches = allCandidates
        .map((candidateValue, position) => ({ candidateValue, position }))
        .filter(({ candidateValue }) => String(candidateValue.title || "")
          .toLowerCase().includes(needle));
      if (matches.length
          && !matches.some((match) => match.position === selected)) {
        choose(matches[0].position);
      }
    };

    const tagCheckKey = (value) =>
      String(value || "").replace(/-/g, " ").replace(/\s+/g, " ").trim()
        .toLowerCase();
    // The reviewed result is the exact tag/performer list apply writes. The
    // backend replaces the scene's list with these names, so there is no
    // include/exclude protocol and a fresh scrape cannot add anything new.
    const reviewedEntityNameKey = (item) => tagCheckKey(
      (item && (item.matched_name || item.name)) || item);
    const isReviewedRemoval = (item, list) => list.some((entry) => {
      if (entry && item && entry.id && item.id
          && String(entry.id) === String(item.id)) return true;
      const entryKey = reviewedEntityNameKey(entry);
      return Boolean(entryKey)
        && entryKey === reviewedEntityNameKey(item);
    });
    const dedupeNames = (names) => {
      const seen = new Set();
      const result = [];
      for (const raw of names) {
        const name = String(raw || "").trim();
        const key = tagCheckKey(name);
        if (!key || seen.has(key)) continue;
        seen.add(key);
        result.push(name);
      }
      return result;
    };
    const reviewedTagNames = () => {
      const currentTags = (preview && preview.scene
        && preview.scene.tags) || [];
      const proposedTags = candidate
        ? (candidate.tag_matches || candidate.tags || []) : [];
      return dedupeNames([
        ...currentTags
          .filter((tag) => !isReviewedRemoval(tag, deleteTags))
          .map((tag) => tag.name),
        ...proposedTags
          .filter((tag) => !excludedTags.includes(tag.name)
            && !isReviewedRemoval(tag, deleteTags))
          .map((tag) => tag.matched_name || tag.name),
        ...extraTags,
      ]);
    };
    const reviewedPerformerNames = () => {
      const currentPeople = (preview && preview.scene
        && preview.scene.performers) || [];
      const proposedPeople = candidate ? (candidate.performers || []) : [];
      return dedupeNames([
        ...currentPeople
          .filter((person) => !isReviewedRemoval(person, deletePerformers))
          .map((person) => person.name),
        ...proposedPeople
          .filter((person) => !excludedPerformers.includes(person.name)
            && !isReviewedRemoval(person, deletePerformers))
          .map((person) => person.matched_name || person.name),
        ...extraPerformers,
      ]);
    };
    // Ask Stash whether a manually typed tag already exists. The backend uses
    // the same normalisation as apply, so the pill can say "match" (with the
    // canonical name) or "will create" rather than always showing NEW.
    const checkExtraTag = (name) => {
      const key = tagCheckKey(name);
      if (!key) return;
      setExtraTagChecks((current) => ({ ...current, [key]: null }));
      runOperation({ mode: "tag_check", name }).then((data) => {
        if (!data) return;
        setExtraTagChecks((current) => ({ ...current, [key]: data }));
      }).catch(() => {
        setExtraTagChecks((current) => {
          const next = { ...current };
          delete next[key];
          return next;
        });
      });
    };
    const addExtraValue = (value, setValue, list, setList, onAdded) => {
      const text = String(value || "").trim();
      if (!text) return;
      if (!list.some((item) =>
        String(item).toLowerCase() === text.toLowerCase())) {
        setList([...list, text]);
        if (onAdded) onAdded(text);
      }
      setValue("");
    };

    const start = async () => {
      setError("");
      try {
        await runOperation({
          mode: "scan_enqueue",
          scope,
          folder,
          limit: String(limit),
          deep_scan: deepScan,
          ignore_existing_urls: ignoreExistingMetadata || filenameOnly,
          prefer_filename: ignoreExistingMetadata || filenameOnly,
          filename_only: filenameOnly,
        });
        await refresh();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      }
    };

    const resume = async () => {
      setError("");
      try {
        await runOperation({ mode: "scan_enqueue", resume: 1 });
        await refresh();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      }
    };

    const mark = async (status, extra = {}) => {
      if (!item) return;
      await runOperation({
        mode: "review_mark", scene_id: item.id, status, ...extra,
      });
      await refresh();
    };

    const ignoreItem = async () => {
      if (!item || ignoring || actionsLocked) return;
      setIgnoring(true);
      setError("");
      try {
        await mark("ignored");
        advanceToNextAction();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        setIgnoring(false);
      }
    };

    const returnToReview = async () => {
      if (!item || returning || actionsLocked) return;
      setReturning(true);
      setError("");
      try {
        await runOperation({
          mode: "review_mark", scene_id: String(item.id), status: "pending",
        });
        await refresh();
        // Re-read the pane so the phase label and controls reflect the reset
        // (a returned item scrapes again from phase 1).
        await reloadReview(String(item.id));
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        setReturning(false);
      }
    };

    // Keep Current: write nothing from the scraper.  Unedited, it just logs a
    // keep pass (optionally organising the scene).  With current-side edits it
    // applies those edited values in the foreground, so the result is exactly
    // what the reviewer typed/removed/added in the Current column.
    const keepCurrent = async () => {
      if (!item || keeping || actionsLocked || mutationInFlightRef.current) {
        return;
      }
      mutationInFlightRef.current = true;
      setError("");
      try {
        // The scene's organised state has to be known before the pass starts.
        // An unorganised scene asks whether the pass should organise it;
        // Cancel means keep it unorganised.
        let scene = preview && preview.scene;
        if (!scene) {
          const data = await runOperation({
            mode: "review_get", scene_id: String(item.id),
          });
          scene = (data.preview || {}).scene || {};
        }
        const sceneNow = preview && preview.scene ? preview.scene : scene;
        const scalarKeys = ["title", "code", "date", "details"];
        const rowChecked = (key) => {
          const row = rows.find((entry) => entry.key === key);
          return !row || row.checked;
        };
        const editedValues = {};
        for (const key of scalarKeys) {
          if (!rowChecked(key)) continue;
          const current = String(sceneNow[key] || "");
          const value = currentEdits[key] ?? current;
          if (!sameValue(current, value)) editedValues[key] = value;
        }
        const currentStudioName = String(
          (sceneNow.studio && sceneNow.studio.name) || "");
        const studioValue = String(currentEdits.studio ?? currentStudioName);
        const studioChanged = rowChecked("studio")
          && !sameValue(currentStudioName, studioValue);
        const studioName = studioValue.trim();
        const clearStudio = studioChanged && !studioName;
        const hasEdits = Object.keys(editedValues).length > 0
          || studioChanged || deleteTags.length > 0
          || deletePerformers.length > 0 || deleteUrls.length > 0
          || extraTags.length > 0 || extraPerformers.length > 0
          || extraUrls.length > 0;
        let organize = true;
        if (!sceneNow.organized) {
          organize = window.confirm(
            "This scene is not organised yet.\n\n"
            + "Organise it as part of keeping these current values?\n\n"
            + "OK = keep and organise\n"
            + "Cancel = keep without organising");
        }
        setKeeping(true);
        if (!hasEdits) {
          // Nothing edited: log the keep pass in apply history with a
          // before-snapshot so it can be undone, and write nothing.
          await runOperation({
            mode: "apply",
            scene_id: String(item.id),
            fields: [],
            organized: organize,
            keep_as_is: true,
          });
          await mark("applied", { kept: true });
          // Re-read the scene so the Current column shows Stash's state.
          await reloadReview(String(item.id));
          // Keeping leaves the scene in the list; move on now.
          advanceToNextAction();
          return;
        }
        // Edited: apply the current-side values. No scraper is involved, so
        // the merge starts from what the scene already has.
        const fields = Object.keys(editedValues);
        if (studioChanged) fields.push("studio");
        if (deleteTags.length || extraTags.length) fields.push("tags");
        if (deletePerformers.length || extraPerformers.length) {
          fields.push("performers");
        }
        if (deleteUrls.length || extraUrls.length) fields.push("urls");
        // Keep Current writes exactly the current-side result: kept values
        // minus removals, plus anything typed into the Current column.
        const finalTags = dedupeNames([
          ...((sceneNow.tags || [])
            .filter((tag) => !isReviewedRemoval(tag, deleteTags))
            .map((tag) => tag.name)),
          ...extraTags,
        ]);
        const finalPerformers = dedupeNames([
          ...((sceneNow.performers || [])
            .filter((person) => !isReviewedRemoval(person, deletePerformers))
            .map((person) => person.name)),
          ...extraPerformers,
        ]);
        await runOperation({
          mode: "apply",
          scene_id: String(item.id),
          scraper: "",
          preview_rev: String((preview && preview.rev) || ""),
          fields,
          organized: organize,
          keep_as_is: true,
          allow_empty_manual: true,
          manual_values: editedValues,
          manual_studio: studioName,
          clear_studio: clearStudio,
          performers: finalPerformers,
          tags: finalTags,
          delete_urls: deleteUrls,
          extra_urls: extraUrls,
        });
        await refresh();
        await reloadReview(String(item.id));
        advanceToNextAction();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        mutationInFlightRef.current = false;
        setKeeping(false);
      }
    };

    const resetAll = async () => {
      const laneBusy = (lane) => applyJobs.some((job) => {
        if (job.status !== "queued" && job.status !== "applying") return false;
        return lane === "apply"
          ? job.type === "apply"
          : job.type !== "apply";
      });
      const busyLanes = ["apply", "scrape"].filter(laneBusy);
      if (!window.confirm(
        "Reset the entire review state?\n\n"
        + "This clears the current review list, all completed tasks, "
        + "the job queue, and applied/ignored history.\n\n"
        + "The queue runners are stopped and restarted.")) {
        return;
      }
      if (busyLanes.length) {
        const names = busyLanes.join(" and ");
        const applying = applyJobs.some((job) => job.status === "applying");
        if (!window.confirm(
          `The ${names} queue ${busyLanes.length > 1 ? "are" : "is"} busy.\n\n`
          + (applying
            ? "A job that is applying right now will be interrupted and "
              + "will not be retried.\n\n"
            : "Queued jobs will be discarded.\n\n")
          + `Stop the ${names} queue runner`
          + `${busyLanes.length > 1 ? "s" : ""} and reset anyway?`)) {
          return;
        }
      }
      if (resetting) return;
      setResetting(true);
      setError("");
      try {
        await runOperation({ mode: "reset_all" });
        await refresh();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        setResetting(false);
      }
    };

    const focusReviewItem = (sceneId, latest) => {
      const items = (latest && latest.items) || [];
      const reviewable = items.filter((entry) =>
        entry.status !== "deleted");
      const pos = reviewable.findIndex(
        (entry) => String(entry.id) === String(sceneId));
      if (pos >= 0) {
        viewedIdRef.current = String(sceneId);
        setIndex(pos);
        replaceSceneHash(sceneId);
      }
    };

    const goToHistoryItem = (row) => {
      const sceneId = String(row.sceneId);
      if (row.status === "Deleted") return;
      // Every non-deleted item stays in the review list now: select it as-is
      // instead of flipping its status back to pending.
      const pos = visibleItems.findIndex(
        (entry) => String(entry.id) === sceneId);
      if (pos < 0) {
        setError(`Scene ${sceneId} is no longer in the review list.`);
        return;
      }
      viewedIdRef.current = sceneId;
      setIndex(pos);
      replaceSceneHash(sceneId);
      window.scrollTo({ top: 0, behavior: "smooth" });
    };

    const undoApply = async (sceneId) => {
      if (undoingId) return;
      setUndoingId(String(sceneId));
      setError("");
      try {
        await runOperation({ mode: "undo_apply", scene_id: sceneId });
        focusReviewItem(sceneId, await refresh());
        await reloadReview(String(sceneId));
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        setUndoingId("");
      }
    };

    // Send a done item back to the pending review list without reverting the
    // metadata (Useful after a Keep Current pass: the scene keeps its values but
    // can be reviewed/applied again).
    const deleteCurrentScene = async () => {
      if (!item || deleting) return;
      mutationInFlightRef.current = true;
      setDeleting(true);
      setDeletingId(String(item.id));
      setDeleteError("");
      try {
        await runOperation({
          mode: "delete_scene",
          scene_id: item.id,
          delete_file: deleteFile,
          delete_generated: deleteGenerated,
        });
        setDeleteOpen(false);
        await refresh();
        // The deleted scene leaves the review list, so move on to the next
        // item that still needs action (or back to the top of the page when
        // nothing is waiting).
        advanceToNextAction();
      } catch (exc) {
        setDeleteError(String(exc && exc.message || exc));
      } finally {
        mutationInFlightRef.current = false;
        setDeleting(false);
        setDeletingId("");
      }
    };

    const startQueue = (force = false) => {
      // The queue runs two workers (apply and scrape).  Only spawn a worker
      // for a lane that has queued work and no runner, so a busy apply never
      // blocks a queued scrape and repeated polls do not pile up processes.
      const queued = applyJobs.filter((job) => job.status === "queued");
      if (!queued.length) return;
      const needApply = queued.some((job) => job.type === "apply")
        && !(state && state.queue_running);
      const needScrape = queued.some((job) => job.type !== "apply")
        && !(state && state.scrape_queue_running);
      if (!needApply && !needScrape) return;
      const now = Date.now();
      const wait = 5000 - (now - queueStartRef.current);
      if (!force && wait > 0) {
        if (!queueRetryTimer.current) {
          queueRetryTimer.current = setTimeout(() => {
            queueRetryTimer.current = null;
            startQueue(true);
          }, wait);
        }
        return;
      }
      queueStartRef.current = now;
      // Spawn the detached workers through a quick plugin operation. Using a
      // Stash task here would occupy Stash's single job slot for the whole
      // queue and block screenshots and other jobs.
      runOperation({ mode: "queue_start" }).catch(() => {});
    };

    const apply = async ({ organizedOnly = false } = {}) => {
      if (!preview || !item || itemApplied || applying || keeping
          || actionsLocked || mutationInFlightRef.current) return;
      if (!organizedOnly && candidate && candidate.weak && !window.confirm(
        `Weak match: score ${Number(candidate.score || 0).toFixed(3)} is below `
        + `${candidate.required_score || "the"} threshold. Apply anyway?`)) {
        return;
      }
      const existingJob = applyJobs.find((job) =>
        job.type === "apply"
        && String(job.sceneId) === String(item.id)
        && (job.status === "queued" || job.status === "applying"));
      if (existingJob) return;
      let organizeAfter = Boolean(markOrganized) && !alreadyOrganized;
      if (organizedOnly) {
        organizeAfter = true;
      } else if (!markOrganized && !alreadyOrganized) {
        // The Organised box is unticked: ask whether this scene should be
        // organised after the apply instead of silently leaving it pending.
        organizeAfter = window.confirm(
          "This scene is not organised.\n\n"
          + "Do you want to organise it after applying?");
      }
      const fields = rows
        .filter((row) => row.checked
          || (row.key === "tags" && deleteTags.length)
          || (row.key === "performers" && deletePerformers.length)
          || (row.key === "urls" && deleteUrls.length))
        .map((row) => row.key);
      if (coverChoice === "scraper" && !fields.includes("cover")) {
        fields.push("cover");
      }
      if (coverChoice === "none" && !fields.includes("cover")) {
        fields.push("cover");
      }
      if (deleteTags.length && !fields.includes("tags")) fields.push("tags");
      if (deletePerformers.length && !fields.includes("performers")) {
        fields.push("performers");
      }
      if (deleteUrls.length && !fields.includes("urls")) fields.push("urls");
      if (extraPerformers.length && !fields.includes("performers")) {
        fields.push("performers");
      }
      if (extraTags.length && !fields.includes("tags")) fields.push("tags");
      if (extraUrls.length && !fields.includes("urls")) fields.push("urls");
      if (studioEdited && !fields.includes("studio")) {
        fields.push("studio");
      }
      for (const key of Object.keys(manualValues)) {
        if (!fields.includes(key)) fields.push(key);
      }
      if (organizedOnly) fields.length = 0;
      if (!fields.length && !organizeAfter) {
        // Nothing to apply: move on (or back from the last entry).
        advanceToNextAction();
        return;
      }
      const target = item;
      const targetCandidate = candidate || {};
      const targetPreview = preview;
      // Send the exact reviewed result, not include/exclude lists.
      const finalTags = reviewedTagNames();
      const finalPerformers = reviewedPerformerNames();
      mutationInFlightRef.current = true;
      setApplying(true);
      setApplyingLabel(organizedOnly ? "Organising…" : "Applying…");
      setError("");
      try {
        // Run the apply in the foreground and wait for Stash to finish before
        // refreshing the queue and moving on to the next item.
        await runOperation({
          mode: "apply",
          scene_id: String(target.id),
          scraper: targetCandidate.scraper || "",
          title: targetPreview.source_title,
          url: targetCandidate.source_url || targetPreview.source_url,
          result_index: targetCandidate.result_index || 0,
          result_url: targetCandidate.result_url || "",
          preview_rev: String(
            (targetPreview && targetPreview.rev) || ""),
          url_only: Boolean(targetPreview && targetPreview.url_only),
          generic: Boolean(targetCandidate.generic),
          fields,
          organized: organizeAfter,
          performers: finalPerformers,
          tags: finalTags,
          ignore_existing_urls: Boolean(
            preview && preview.ignore_existing_urls),
          filename_only: Boolean(
            preview && preview.filename_only && !preview.deepened),
          delete_urls: deleteUrls,
          extra_urls: extraUrls,
          manual_studio: studioEdited ? studioText.trim() : "",
          manual_values: manualValues,
          clear_cover: coverChoice === "none",
        });
        await refresh();
        await reloadReview(String(target.id));
        advanceToNextAction();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        mutationInFlightRef.current = false;
        setApplying(false);
        setApplyingLabel("");
      }
    };

    const clearCurrentData = async () => {
      if (!item || clearing || actionsLocked || mutationInFlightRef.current) {
        return;
      }
      if (!window.confirm(
        "Clear all metadata from this scene?\n\n"
        + "Title, code, details, director, date, studio, performers, tags, "
        + "movies, groups, galleries, cover, rating, Stash IDs and external "
        + "URLs are removed.\n\n"
        + "Jellyfin links, oshash/phash fingerprints and generated previews "
        + "are kept, and a fresh thumbnail is taken from the video.")) {
        return;
      }
      mutationInFlightRef.current = true;
      setClearing(true);
      setError("");
      try {
        const data = await runOperation({
          mode: "clear_current", scene_id: String(item.id),
        });
        if (data && data.scene) {
          setCurrent((prev) => (prev ? {
            ...prev,
            preview: {
              ...(prev.preview || {}),
              scene: data.scene,
              // clear_current returns the item to review, which stamps a new
              // preview revision. Adopt it so a Keep Current queued from this
              // pane is not rejected as a stale preview.
              ...(data.preview_rev ? { rev: data.preview_rev } : {}),
            },
          } : prev));
          setRows(fieldRows(data.scene, candidate || {}, true,
            Boolean(preview && preview.filename_only && !preview.deepened)));
          if (data.thumbnail) showThumbnail(data.thumbnail);
          if (data.thumbnail_ready === false) {
            startThumbnailPoll(String(item.id));
          }
          setCoverChoice("current");
          setDeleteTags([]);
          setDeletePerformers([]);
          setDeleteUrls([]);
        }
        await refresh();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
        mutationInFlightRef.current = false;
        setClearing(false);
      }
    };

    const copyFilename = async (value) => {
      if (!value) return;
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(value);
        } else {
          const area = document.createElement("textarea");
          area.value = value;
          area.style.position = "fixed";
          area.style.opacity = "0";
          document.body.appendChild(area);
          area.select();
          document.execCommand("copy");
          area.remove();
        }
        setCopiedFilename(true);
        window.setTimeout(() => setCopiedFilename(false), 1500);
      } catch (_) {
        // Clipboard permissions can be denied; leave the heading unchanged.
      }
    };

    const queueDeepen = async (query, url) => {
      if (!item || !current) return;
      const existing = applyJobs.find((job) =>
        job.type === "deepen"
        && String(job.sceneId) === String(item.id)
        && (job.status === "queued" || job.status === "applying"));
      if (existing) return;
      const label = item.file || item.title || `scene ${item.id}`;
      // Queueing a dig leaves this scene in the review list until the dig
      // finishes, so line up the next (or previous) item that still needs
      // action and move to it as soon as the job is queued.
      try {
        await runOperation({
          mode: "queue_enqueue",
          job: {
            type: "deepen",
            sceneId: String(item.id),
            label: query
              ? `Deep search: ${query}`
              : url ? `Deep search URL: ${url}` : `Next Scrape Phase: ${label}`,
            payload: {
              scene_id: String(item.id),
              ...(query ? { search_title: query } : {}),
              ...(url ? { search_url: url } : {}),
              // A new search string restarts at phase 1, so never carry the
              // previous preview's phase into its queue row; only Next Scrape
              // Phase inherits the stored phase.
              ...(!url && !query && preview ? {
                dig_phase: Number(preview.dig_phase) || 0,
                dig_phases: Number(preview.dig_phases) || 0,
                dig_phase_name: String(preview.dig_phase_name || ""),
              } : {}),
            },
          },
        });
        pendingDeepenRef.current = String(item.id);
        pendingDeepenActiveRef.current = false;
        await refresh();
        // Move on to the next item awaiting action; when none is left, scroll
        // back to the top so the navigation buttons stay visible while the
        // dig (and any queued jobs) finish.
        advanceToNextAction();
        startQueue();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      }
    };

    const digDeeper = () => {
      if (!canDig) return;
      queueDeepen("", "");
    };

    const deepSearch = () => {
      const value = searchQuery.trim();
      if (!value) return;
      if (/^https?:\/\//i.test(value)) {
        queueDeepen("", value);
      } else {
        queueDeepen(value, "");
      }
    };

    // Start the durable queue when queued jobs are present after a reload.
    React.useEffect(() => {
      if (queueBootRef.current) return;
      if (applyJobs.some((job) => job.status === "queued")) {
        queueBootRef.current = true;
        startQueue();
      }
    }, [applyJobs.length]);

    const counts = (state && state.counts) || {};
    const progress = state && state.total
      ? Math.min(1, (state.scanned || 0) / state.total) : 0;
    const card = {
      background: COLORS.panel,
      border: `1px solid ${COLORS.line}`,
      borderRadius: "10px",
      padding: "14px",
      marginBottom: "16px",
    };
    const fieldRow = {
      display: "grid",
      gridTemplateColumns: "26px 110px minmax(0,1fr) minmax(0,1fr)",
      gap: "10px",
      alignItems: "start",
      padding: "8px 0",
      borderBottom: `1px solid ${COLORS.line}`,
    };
    const pageButton = {
      ...S.button, position: "static", right: "auto", bottom: "auto",
      zIndex: "auto", boxShadow: "none",
    };
    // Navigation stays low-key: green text when the step is available, neutral
    // otherwise.  Only "Next (to action)" and Search Again are filled green.
    const navButton = () => pageButton;
    const navTextButton = (enabled) => (enabled
      ? { ...pageButton, color: COLORS.green, fontWeight: 600 }
      : pageButton);
    const greenButton = (enabled) => (enabled
      ? { ...pageButton, background: COLORS.green,
          borderColor: COLORS.green, color: "#fff", fontWeight: 600 }
      : pageButton);
    const blueTextButton = (enabled) => (enabled
      ? { ...pageButton, color: COLORS.accent, fontWeight: 600 }
      : { ...pageButton, color: COLORS.muted, cursor: "not-allowed" });
    const darkBlueButton = (enabled) => ({
      ...pageButton, background: COLORS.darkBlue,
      borderColor: COLORS.darkBlue, color: "#eaf3fc", fontWeight: 600,
      ...(enabled ? {} : { opacity: 0.55, cursor: "not-allowed" }),
    });
    const dangerButton = {
      ...pageButton, borderColor: COLORS.error, color: COLORS.error,
    };
    const historyCell = {
      padding: "6px 8px", borderBottom: `1px solid ${COLORS.line}`,
      verticalAlign: "middle",
    };
    const historyHead = {
      ...historyCell, textAlign: "left", color: COLORS.muted,
      fontWeight: 600,
    };
    const historyStatusColor = (status) => (
      status === "Failed" || status === "Deleted" || status === "Deleting"
        ? COLORS.error
        : status === "Applied" || status === "Done" || status === "Kept"
          || status === "ready"
          ? COLORS.ok
        : status === "Ignored" ? COLORS.muted
        : COLORS.accent);
    const historyActionColor = (action) => {
      const label = String(action || "");
      if (/delete/i.test(label)) return COLORS.error;
      if (/updated/i.test(label)) return COLORS.accent;
      if (/keep/i.test(label)) return COLORS.ok;
      if (/ignore/i.test(label)) return COLORS.muted;
      if (/apply/i.test(label)) return COLORS.accent;
      return COLORS.warn;
    };
    // Under the filename the queue shows what the scrapers were asked for.
    // Applied/updated rows are done, so they show the scene title Stash now
    // has instead of the search that produced it.
    const queueRowDetail = (row) => {
      const applied = row.status === "Applied" || row.status === "Kept";
      return {
        label: applied ? "Title" : "Search",
        value: String((applied ? row.sceneTitle : row.searchTerm) || "").trim(),
        isUrl: !applied && Boolean(row.searchIsUrl),
      };
    };
    const historyPill = (color) => ({
      display: "inline-block", padding: "1px 8px", borderRadius: "999px",
      border: `1px solid ${color}`, background: "transparent",
      color, fontSize: "11px", fontWeight: 600, lineHeight: "1.4",
      whiteSpace: "nowrap",
    });
    const historyFilterButton = (active, color) => ({
      ...pageButton, padding: "3px 8px",
      borderColor: active ? color : COLORS.line,
      background: COLORS.panel,
      color, fontWeight: active ? 600 : 400,
    });
    // Compact outlined buttons keep their button shape while carrying the
    // status colour.
    const historyTextButton = (color) => ({
      ...pageButton, padding: "3px 8px", borderColor: color,
      background: COLORS.panel, color, fontWeight: 600,
    });
    const toggleValue = (value, list, setList) => {
      setList(list.includes(value)
        ? list.filter((item) => item !== value)
        : [...list, value]);
    };
    const proposedCell = (row) => {
      const keyOf = (value) => String(value || "")
        .toLowerCase().replace(/[^a-z0-9]+/g, "");
      if (row.key === "title") {
        const same = sameValue(
          (preview.scene || {}).title, (candidate || {}).title);
        return h("span", { style: same ? { color: COLORS.ok } : S.cell },
          row.proposed || "—");
      }
      if (row.key === "urls") {
        const currentUrls = ((preview.scene || {}).urls) || [];
        const candidateUrls = ((candidate || {}).urls || []);
        const currentSet = new Set(currentUrls);
        const matched = candidateUrls.filter((url) => currentSet.has(url));
        const newUrls = candidateUrls.filter((url) => !currentSet.has(url));
        if (!candidateUrls.length) return h("span", { style: { ...S.muted } }, "—");
        return h("div", null,
          matched.map((url) => h(UrlLine, { key: url, url, matched: true })),
          newUrls.map((url) => h(UrlLine, { key: url, url, isNew: true })));
      }
      if (row.key === "studio") {
        // Plain editable text (never rendered as a pill), with a compact
        // Match / Will create badge from the live Stash lookup beside it.
        const name = studioText.trim();
        const check = studioCheck;
        const fresh = Boolean(check) && name
          && String(check.name || "").toLowerCase() === name.toLowerCase();
        const badge = !name ? ""
          : !fresh ? "checking…"
          : check.banned ? "BANNED"
            : check.exists ? "MATCH"
              : check.will_create ? "WILL CREATE" : "—";
        const color = badge === "BANNED" ? COLORS.error
          : badge === "MATCH" ? COLORS.ok
            : badge === "WILL CREATE" ? COLORS.warn : COLORS.muted;
        const detail = fresh && check.matched_name
          && check.matched_name.toLowerCase() !== name.toLowerCase()
          ? `Stash studio: ${check.matched_name}` : "Studio name";
        return h("div", {
          style: { display: "flex", alignItems: "center", gap: "6px",
            flexWrap: "wrap", minWidth: 0 },
        },
          h("input", {
            type: "text", value: studioText,
            placeholder: "Studio name…",
            onChange: (e) => setStudioText(e.target.value),
            style: {
              padding: "4px 8px", borderRadius: "8px",
              border: `1px solid ${COLORS.line}`,
              background: COLORS.bg, color: COLORS.text,
              font: "12px/1.2 system-ui, sans-serif",
              minWidth: "160px", flex: "0 1 240px",
            },
          }),
          badge && h("span", {
            title: detail,
            style: {
              display: "inline-flex", alignItems: "center",
              padding: "2px 7px", borderRadius: "999px",
              border: `1px solid ${color}`, background: `${color}1f`,
              color, fontSize: "10px", fontWeight: 700,
              letterSpacing: "0.03em", whiteSpace: "nowrap",
              textTransform: "uppercase",
            },
          }, badge));
      }
      if (row.key === "performers" && candidate && (candidate.performers || []).length) {
        const currentPerformers = (preview.scene || {}).performers || [];
        const currentIds = new Set(currentPerformers
          .map((person) => person && person.id).filter(Boolean).map(String));
        const currentNames = new Set(currentPerformers
          .map((person) => keyOf(person && person.name)).filter(Boolean));
        const matching = [];
        const newPeople = [];
        for (const person of candidate.performers) {
          const name = person.matched_name || person.name;
          const onScene = (person.id && currentIds.has(String(person.id)))
            || currentNames.has(keyOf(name));
          if (onScene) {
            // Keep the current entity so clicking the proposed pill can mark
            // it for removal even though it appears on both sides.
            const currentPerson = currentPerformers.find((entry) =>
              (person.id && entry.id
                && String(entry.id) === String(person.id))
              || keyOf(entry.name) === keyOf(name)) || {
                id: person.id, name: name,
              };
            matching.push({ label: name, person: currentPerson });
          } else {
            newPeople.push(person);
          }
        }
        // Current-only performers stay on the scene unless marked for removal;
        // show them on the proposed side as kept so the result is visible.
        const currentOnly = currentPerformers.filter((person) => {
          const name = person && (person.name || "");
          return !((person && person.id && currentIds.has(String(person.id)))
            || currentNames.has(keyOf(name)));
        });
        const keptPeople = currentOnly.filter((person) =>
          !isDeleteMarked(person, deletePerformers));
        const hasAny = matching.length || newPeople.length || keptPeople.length;
        return h("div", null,
          !hasAny && h("div", { style: { ...S.muted } }, "—"),
          hasAny && h("div", {
            style: { display: "flex", flexWrap: "wrap", gap: "4px" },
          },
            matching.map(({ label, person }) => h(Pill, {
              key: `equal:${label}`,
              label,
              kind: "equal",
              detail: "On the scene and in the scrape result; click to remove",
              excluded: isDeleteMarked(person, deletePerformers),
              onClick: () =>
                toggleDelete(person, deletePerformers, setDeletePerformers),
            })),
            newPeople.map((person) =>
              h(Pill, {
                key: person.id || person.name,
                label: person.matched_name || person.name,
                kind: person.exists ? "match" : "create",
                detail: person.source === "tag" ? "from tag" : "performer",
                excluded: excludedPerformers.includes(person.name),
                onClick: () => {
                  const next = excludedPerformers.includes(person.name)
                    ? excludedPerformers.filter((name) => name !== person.name)
                    : [...excludedPerformers, person.name];
                  setExcludedPerformers(next);
                  const remaining = newPeople.filter(
                    (entry) => !next.includes(entry.name));
                  setRows((currentRows) => currentRows.map((row) =>
                    row.key === "performers"
                      ? { ...row, checked: remaining.length > 0
                          || deletePerformers.length > 0 }
                      : row));
                },
              })),
            keptPeople.map((person) =>
              h(Pill, {
                key: `kept:${person.id || person.name}`,
                label: person.name,
                kind: "plain",
                detail: "Kept from the current scene; click to remove",
                onClick: () =>
                  toggleDelete(person, deletePerformers, setDeletePerformers),
              }))));
      }
      if (row.key === "tags" && candidate && (candidate.tag_matches || []).length) {
        const currentTags = (preview.scene || {}).tags || [];
        const currentIds = new Set(currentTags
          .map((tag) => tag && tag.id).filter(Boolean).map(String));
        const currentNames = new Set(currentTags
          .map((tag) => keyOf(tag && tag.name)).filter(Boolean));
        // Every scraper tag is treated the same on the Proposed side,
        // whether or not it already exists on the scene: clicking toggles
        // whether it is part of the result. Matching a current tag is not a
        // reason to switch to delete-current behaviour.
        const proposedTags = candidate.tag_matches;
        // Current-only tags are kept by default; show them on the proposed
        // side as kept so the reviewer can see the merged result.
        const currentOnly = currentTags.filter((tag) => {
          const name = tag && (tag.name || "");
          return !((tag && tag.id && currentIds.has(String(tag.id)))
            || currentNames.has(keyOf(name)));
        });
        const keptTags = currentOnly.filter((tag) =>
          !isDeleteMarked(tag, deleteTags));
        const hasAny = proposedTags.length || keptTags.length;
        return h("div", null,
          !hasAny && h("div", { style: { ...S.muted } }, "—"),
          hasAny && h("div", {
            style: { display: "flex", flexWrap: "wrap", gap: "4px" },
          },
            proposedTags.map((tag) =>
              h(Pill, {
                key: `tag:${tag.id || tag.name}`,
                label: tag.matched_name || tag.name,
                kind: (tag.exists || tag.id) ? "match" : "create",
                detail: tag.name,
                excluded: excludedTags.includes(tag.name),
                onClick: () => {
                  const next = excludedTags.includes(tag.name)
                    ? excludedTags.filter((name) => name !== tag.name)
                    : [...excludedTags, tag.name];
                  setExcludedTags(next);
                  const remaining = proposedTags.filter(
                    (entry) => !next.includes(entry.name));
                  setRows((currentRows) => currentRows.map((row) =>
                    row.key === "tags"
                      ? { ...row, checked: remaining.length > 0
                          || keptTags.length > 0 || deleteTags.length > 0 }
                      : row));
                },
              })),
            keptTags.map((tag) =>
              h(Pill, {
                key: `kept:${tag.id || tag.name}`,
                label: tag.name,
                kind: "plain",
                detail: "Kept from the current scene; click to remove",
                onClick: () => toggleDelete(tag, deleteTags, setDeleteTags),
              }))));
      }
      return row.proposed || "—";
    };

    const deleteItemKey = (item) => String(
      (item && (item.id || item.name)) || "");
    const isDeleteMarked = (item, list) => list.some(
      (entry) => deleteItemKey(entry) === deleteItemKey(item));
    const toggleDelete = (item, list, setList) => {
      const key = deleteItemKey(item);
      setList(list.some((entry) => deleteItemKey(entry) === key)
        ? list.filter((entry) => deleteItemKey(entry) !== key)
        : [...list, item]);
    };
    // Clicking a current-side pill toggles whether that current value is kept.
    // Removal is also available from the proposed "kept" pill.
    // Marks every current tag/performer for removal. Proposed values are
    // untouched, so a scrape result can still add its own entries.
    const removeAllControl = (items, list, setList) => {
      const keys = new Set(items.map(deleteItemKey));
      const allMarked = items.length > 0
        && items.every((item) => isDeleteMarked(item, list));
      return h("button", {
        type: "button",
        title: allMarked
          ? "Keep all current values"
          : "Remove all current values",
        onClick: () => {
          setList(allMarked
            ? list.filter((entry) => !keys.has(deleteItemKey(entry)))
            : items.slice());
        },
        style: {
          background: "transparent", border: "none",
          color: allMarked ? COLORS.muted : COLORS.error,
          cursor: "pointer", fontSize: "11px", lineHeight: 1,
          padding: "2px 4px", flex: "0 0 auto", textDecoration: "underline",
        },
      }, allMarked ? "Keep all" : "Remove all");
    };

    const currentEditStyle = {
      width: "100%", boxSizing: "border-box", padding: "6px 8px",
      borderRadius: "8px", border: `1px solid ${COLORS.line}`,
      background: COLORS.bg, color: COLORS.text,
      font: "12px/1.4 system-ui, sans-serif", resize: "vertical",
    };
    // Every current scalar is editable in place.  The field renders as plain
    // text until its edit button is pressed; a changed value is shown in the
    // accent colour and Keep Current applies it exactly like a scraper result.
    const currentValueFor = (key) => (key === "studio"
      ? String((currentScene && currentScene.studio
        && currentScene.studio.name) || "")
      : String((currentScene && currentScene[key]) || ""));
    const toggleCurrentEditor = (key) =>
      setOpenCurrentEditors((current) => ({
        ...current, [key]: !current[key],
      }));
    const currentEditor = (row) => {
      const key = row.key;
      const value = currentEdits[key] ?? currentValueFor(key);
      const changed = !sameValue(currentValueFor(key), value);
      const common = {
        value,
        disabled: actionsLocked,
        title: changed
          ? "Edited current value — Keep Current applies it"
          : "Edit the current value; Keep Current applies it",
        onChange: (e) => setCurrentEdits((current) => ({
          ...current, [key]: e.target.value,
        })),
        style: changed
          ? { ...currentEditStyle, borderColor: COLORS.accent }
          : currentEditStyle,
      };
      if (key === "details") {
        return h("textarea", { ...common, rows: 3, placeholder: "No details" });
      }
      if (key === "date") {
        return h("input", {
          ...common, type: "text", placeholder: "No date (YYYY-MM-DD)",
        });
      }
      return h("input", {
        ...common, type: "text", placeholder: `No ${row.label.toLowerCase()}`,
      });
    };
    // Edit controls sit to the right of the value, mirroring the Proposed
    // column's pencil so the Current column is not a wall of text inputs.
    // An empty studio shows a + instead: there is nothing to edit yet, so the
    // control adds a studio name (Keep Current creates or keeps it).
    const currentEditControl = (row) => {
      const open = Boolean(openCurrentEditors[row.key]);
      const emptyStudio = row.key === "studio" && !open
        && !String(currentEdits[row.key] ?? currentValueFor(row.key)).trim();
      return h("button", {
        type: "button",
        disabled: actionsLocked,
        title: open
          ? `Done editing current ${row.label.toLowerCase()}`
          : emptyStudio
            ? "Add a studio to this scene"
            : `Edit current ${row.label.toLowerCase()}`,
        onClick: () => toggleCurrentEditor(row.key),
        style: {
          border: "none", background: "transparent",
          color: open ? COLORS.accent : COLORS.muted,
          cursor: actionsLocked ? "default" : "pointer",
          padding: "0 2px", fontSize: emptyStudio ? "15px" : "13px",
          lineHeight: 1, flex: "0 0 auto",
        },
      }, emptyStudio ? "+" : "✎");
    };
    const currentScalarCell = (row) => {
      const key = row.key;
      const value = currentEdits[key] ?? currentValueFor(key);
      const changed = !sameValue(currentValueFor(key), value);
      const open = Boolean(openCurrentEditors[key]);
      return h("div", {
        style: { display: "flex", alignItems: "flex-start", gap: "6px" },
      },
        h("div", { style: { flex: "1 1 auto", minWidth: 0 } },
          open ? currentEditor(row) : h("div", {
            title: changed
              ? "Edited current value — Keep Current applies it"
              : undefined,
            style: {
              whiteSpace: "pre-wrap", wordBreak: "break-word",
              color: !value ? COLORS.muted : changed ? COLORS.accent : COLORS.text,
              font: "12px/1.4 system-ui, sans-serif",
              padding: "6px 0",
            },
          }, value || "—")),
        currentEditControl(row));
    };

    const currentAddButton = (row, title) => h("button", {
      type: "button",
      disabled: actionsLocked,
      title: actionsLocked ? "Actions are disabled until the running job finishes"
        : title,
      onClick: () => setOpenCurrentEditors((current) => ({
        ...current, [row.key]: !current[row.key],
      })),
      style: {
        border: `1px solid ${COLORS.line}`, background: COLORS.panel,
        color: COLORS.text, borderRadius: "999px", width: "20px",
        height: "20px", lineHeight: "16px",
        cursor: actionsLocked ? "default" : "pointer",
        padding: 0, flex: "0 0 auto", fontSize: "14px",
        alignSelf: "center",
      },
    }, openCurrentEditors[row.key] ? "−" : "+");

    const currentCell = (row) => {
      const keyOf = (value) => String(value || "")
        .toLowerCase().replace(/[^a-z0-9]+/g, "");
      if (row.key === "title" || row.key === "code"
          || row.key === "date" || row.key === "details") {
        return currentScalarCell(row);
      }
      if (row.key === "urls") {
        const currentUrls = ((preview.scene || {}).urls) || [];
        const candidateUrls = ((candidate || {}).urls || []);
        const candidateSet = new Set(candidateUrls);
        const matched = currentUrls.filter((url) => candidateSet.has(url));
        const currentOnly = currentUrls.filter((url) => !candidateSet.has(url));
        if (!currentUrls.length) return h("span", { style: { ...S.muted } }, "—");
        const renderUrl = (url, isMatched) => {
          const deleted = deleteUrls.includes(url);
          return h("div", {
            key: url,
            style: { display: "flex", alignItems: "center", gap: "4px" },
          },
            h(UrlLine, { url, matched: isMatched, muted: !isMatched, deleted }),
            h("button", {
              type: "button",
              title: deleted ? "Keep this URL" : "Remove this URL",
              onClick: () => toggleValue(url, deleteUrls, setDeleteUrls),
              style: {
                background: "transparent", border: "none",
                color: deleted ? COLORS.error : COLORS.muted,
                cursor: "pointer", fontSize: "14px", lineHeight: 1,
                padding: "0 2px", flex: "0 0 auto",
              },
            }, "×"));
        };
        return h("div", null,
          matched.map((url) => renderUrl(url, true)),
          currentOnly.map((url) => renderUrl(url, false)));
      }
      if (row.key === "studio") {
        // Editable like every other current value: press the edit button to
        // type a name or clear it, then Keep Current writes the result
        // (creating the studio if needed).
        return currentScalarCell(row);
      }
      if (row.key === "performers") {
        const currentPeople = (preview.scene || {}).performers || [];
        const proposed = (candidate || {}).performers || [];
        const ids = new Set(proposed.map((p) => p.id).filter(Boolean).map(String));
        const names = new Set(proposed.map((p) => keyOf(p.matched_name || p.name)).filter(Boolean));
        if (!currentPeople.length) {
          return h("div", {
            style: { display: "flex", alignItems: "center", gap: "6px" },
          },
            h("span", { style: { ...S.muted } }, "—"),
            currentAddButton(row, "Add a performer to this scene"));
        }
        const matching = [];
        const currentOnly = [];
        for (const person of currentPeople) {
          const name = person.name || "";
          const shared = (person.id && ids.has(String(person.id)))
            || names.has(keyOf(name));
          if (shared) matching.push(person);
          else currentOnly.push(person);
        }
        return h("div", null,
          h("div", {
            style: { display: "flex", alignItems: "baseline", gap: "8px" },
          },
            h("div", {
              style: { flex: "1 1 auto", minWidth: 0,
                display: "flex", flexWrap: "wrap", gap: "4px" },
            },
              matching.map((person) => {
                const name = person.name || "";
                return h(Pill, {
                  key: `equal:${name}`,
                  label: name,
                  // The proposed column is the result, so a current value that
                  // also appears there is replaced rather than highlighted as
                  // a match. Keep it plain; clicking still marks it for removal.
                  kind: "plain",
                  detail: "Also in the proposed result; click to remove",
                  excluded: isDeleteMarked(person, deletePerformers),
                  onClick: () =>
                    toggleDelete(person, deletePerformers, setDeletePerformers),
                });
              }),
              currentOnly.map((person, i) => {
                const name = person.name || "";
                return h(Pill, {
                  key: person.id || name || i,
                  label: name,
                  kind: "plain",
                  detail: "Kept from the current scene; click to remove",
                  excluded: isDeleteMarked(person, deletePerformers),
                  onClick: () =>
                    toggleDelete(person, deletePerformers, setDeletePerformers),
                });
              }),
              currentAddListFor("performers").map((name, i) => h(Pill, {
                key: `current-add:${name}:${i}`,
                label: name,
                kind: "new",
                detail: "Added on the current side; click to remove",
                onClick: () => removeCurrentEntry("performers", name),
              }))),
            removeAllControl(
              currentPeople, deletePerformers, setDeletePerformers),
            currentAddButton(row, "Add a performer to this scene")));
      }
      if (row.key === "tags") {
        const currentTags = (preview.scene || {}).tags || [];
        const proposed = (candidate || {}).tag_matches
          || (candidate || {}).tags || [];
        const ids = new Set(proposed.map((t) => t.id).filter(Boolean).map(String));
        const names = new Set(proposed.map((t) => keyOf(t.matched_name || t.name)).filter(Boolean));
        if (!currentTags.length && !currentAddListFor("tags").length) {
          return h("div", {
            style: { display: "flex", alignItems: "center", gap: "6px" },
          },
            h("span", { style: { ...S.muted } }, "—"),
            currentAddButton(row, "Add a tag to this scene"));
        }
        const matching = [];
        const currentOnly = [];
        for (const tag of currentTags) {
          const name = tag.name || "";
          const shared = (tag.id && ids.has(String(tag.id)))
            || names.has(keyOf(name));
          if (shared) matching.push(tag);
          else currentOnly.push(tag);
        }
        return h("div", null,
          h("div", {
            style: { display: "flex", alignItems: "baseline", gap: "8px" },
          },
            h("div", {
              style: { flex: "1 1 auto", minWidth: 0,
                display: "flex", flexWrap: "wrap", gap: "4px" },
            },
              matching.map((tag) => {
                const name = tag.name || "";
                return h(Pill, {
                  key: `equal:${name}`,
                  label: name,
                  // The proposed column is the result, so a current value that
                  // also appears there is replaced rather than highlighted as
                  // a match. Keep it plain; clicking still marks it for removal.
                  kind: "plain",
                  detail: "Also in the proposed result; click to remove",
                  excluded: isDeleteMarked(tag, deleteTags),
                  onClick: () => toggleDelete(tag, deleteTags, setDeleteTags),
                });
              }),
              currentOnly.map((tag, i) => {
                const name = tag.name || "";
                return h(Pill, {
                  key: tag.id || name || i,
                  label: name,
                  kind: "plain",
                  detail: "Kept from the current scene; click to remove",
                  excluded: isDeleteMarked(tag, deleteTags),
                  onClick: () => toggleDelete(tag, deleteTags, setDeleteTags),
                });
              }),
              currentAddListFor("tags").map((name, i) => {
                const check = extraTagChecks[tagCheckKey(name)];
                const checking = check === undefined || check === null;
                const exists = Boolean(check && (check.exists || check.id));
                const canonical = (check && check.matched_name) || name;
                return h(Pill, {
                  key: `current-add:${name}:${i}`,
                  label: canonical,
                  kind: checking ? "new" : exists ? "match" : "create",
                  detail: checking
                    ? "Added on the current side; checking Stash… click to remove"
                    : exists
                      ? "Added on the current side — existing tag; click to remove"
                      : "Added on the current side — new tag will be created; click to remove",
                  onClick: () => removeCurrentEntry("tags", name),
                });
              })),
            removeAllControl(currentTags, deleteTags, setDeleteTags),
            currentAddButton(row, "Add a tag to this scene")));
      }
      return h("span", { style: { ...S.cell, ...S.muted } }, row.current || "—");
    };

    const MULTI_MANUAL_FIELDS = new Set(["performers", "tags", "urls"]);
    const SCALAR_EDITABLE_FIELDS = new Set([
      "title", "code", "date", "details",
    ]);
    const toggleEditor = (key) => setOpenEditors((current) => ({
      ...current, [key]: !current[key],
    }));
    const markRowChecked = (key, checked = true) => {
      setRows((currentRows) => currentRows.map((row) =>
        row.key === key ? { ...row, checked } : row));
    };
    const manualListFor = (key) => (
      key === "performers" ? extraPerformers
        : key === "tags" ? extraTags
          : key === "urls" ? extraUrls : []
    );
    const setManualListFor = (key, value) => {
      if (key === "performers") setExtraPerformers(value);
      else if (key === "tags") setExtraTags(value);
      else if (key === "urls") setExtraUrls(value);
    };
    // Additions made with the Current column's + control live in both lists:
    // the extra_* list (so apply adds them) and the current-side list (so the
    // new pill is shown where it was typed).
    const currentAddListFor = (key) => (
      key === "performers" ? currentPerformerAdds
        : key === "tags" ? currentTagAdds : []
    );
    const setCurrentAddListFor = (key, value) => {
      if (key === "performers") setCurrentPerformerAdds(value);
      else if (key === "tags") setCurrentTagAdds(value);
    };
    const currentAddInputFor = (key) => (
      key === "performers"
        ? [currentPerformerInput, setCurrentPerformerInput,
            "Add performer by name…"]
        : [currentTagInput, setCurrentTagInput, "Add tag by name…"]
    );
    const addCurrentEntry = (key, value, clearInput) => {
      const text = String(value || "").trim();
      if (!text) return;
      const exists = (list) => list.some((item) =>
        String(item).toLowerCase() === text.toLowerCase());
      if (!exists(currentAddListFor(key))) {
        setCurrentAddListFor(key, [...currentAddListFor(key), text]);
      }
      if (!exists(manualListFor(key))) {
        setManualListFor(key, [...manualListFor(key), text]);
      }
      // Tags added on the current side are checked against Stash so their pill
      // can say MATCH (existing) or will create (new), the same way the
      // Proposed-side manual additions do.
      if (key === "tags") checkExtraTag(text);
      markRowChecked(key);
      clearInput("");
    };
    const removeCurrentEntry = (key, entry) => {
      setCurrentAddListFor(key,
        currentAddListFor(key).filter((item) => item !== entry));
      setManualListFor(key,
        manualListFor(key).filter((item) => item !== entry));
    };
    const manualInputFor = (key) => (
      key === "performers"
        ? [extraPerformerInput, setExtraPerformerInput,
            "Add performer by name…"]
        : key === "tags"
          ? [extraTagInput, setExtraTagInput, "Add tag by name…"]
          : [extraUrlInput, setExtraUrlInput, "Add source URL…"]
    );
    const manualDisplay = (row) => {
      if (MULTI_MANUAL_FIELDS.has(row.key)) {
        // Values typed into the Current column's + control belong to the
        // Current side only; they are still written by apply (they live in the
        // extra_* list) but must not be echoed back as Proposed pills.
        const currentAdds = new Set(currentAddListFor(row.key)
          .map((item) => String(item).toLowerCase()));
        const values = manualListFor(row.key).filter((entry) =>
          !currentAdds.has(String(entry).toLowerCase()));
        if (!values.length) return null;
        const removeEntry = (entry) => {
          setManualListFor(row.key,
            values.filter((item) => item !== entry));
        };
        return h("div", {
          style: { display: "flex", flexWrap: "wrap", gap: "4px",
            marginTop: "4px" },
        }, values.map((entry) => {
          if (row.key === "tags") {
            const check = extraTagChecks[tagCheckKey(entry)];
            const checking = check === undefined || check === null;
            const exists = Boolean(check && (check.exists || check.id));
            const canonical = (check && check.matched_name) || entry;
            return h(Pill, {
              key: `${row.key}:manual:${entry}`,
              label: canonical,
              kind: checking ? "new" : exists ? "match" : "create",
              detail: checking
                ? "Checking whether this tag exists… click to remove"
                : exists
                  ? "Manual addition — existing tag; click to remove"
                  : "Manual addition — new tag will be created; click to remove",
              onClick: () => removeEntry(entry),
            });
          }
          return h(Pill, {
            key: `${row.key}:manual:${entry}`,
            label: entry, kind: "new",
            detail: "Manual addition; click to remove",
            onClick: () => removeEntry(entry),
          });
        }));
      }
      if (SCALAR_EDITABLE_FIELDS.has(row.key) && manualValues[row.key]) {
        return h("div", {
          style: { marginTop: "4px", color: COLORS.accent, fontSize: "12px" },
        }, `Manual: ${manualValues[row.key]}`);
      }
      return null;
    };
    const manualEditor = (row) => {
      if (MULTI_MANUAL_FIELDS.has(row.key)) {
        const [value, setValue, placeholder] = manualInputFor(row.key);
        return h("div", {
          style: { display: "flex", gap: "6px", alignItems: "center",
            flexWrap: "wrap", marginTop: "6px" },
        },
          h("input", {
            type: "text", value, placeholder,
            onChange: (e) => setValue(e.target.value),
            onKeyDown: (e) => {
              if (e.key === "Enter") {
                addExtraValue(value, setValue,
                  manualListFor(row.key), (next) => {
                    setManualListFor(row.key, next);
                    markRowChecked(row.key);
                  }, row.key === "tags" ? checkExtraTag : undefined);
              }
            },
            style: {
              padding: "6px 8px", borderRadius: "8px",
              border: `1px solid ${COLORS.line}`,
              background: COLORS.bg, color: COLORS.text,
              font: "12px/1.2 system-ui, sans-serif",
              minWidth: "200px", flex: "1 1 200px",
            },
          }),
          h("button", {
            type: "button", style: pageButton,
            onClick: () => addExtraValue(value, setValue,
              manualListFor(row.key), (next) => {
                setManualListFor(row.key, next);
                markRowChecked(row.key);
              }, row.key === "tags" ? checkExtraTag : undefined),
          }, "Add"));
      }
      if (SCALAR_EDITABLE_FIELDS.has(row.key)) {
        const value = manualValues[row.key]
          ?? (candidate ? row.proposed : row.current) ?? "";
        return h("div", {
          style: { display: "flex", gap: "6px", alignItems: "center",
            flexWrap: "wrap", marginTop: "6px" },
        },
          h("input", {
            type: "text", value,
            placeholder: `Edit ${row.label.toLowerCase()}…`,
            onChange: (e) => {
              setManualValues((current) => ({
                ...current, [row.key]: e.target.value,
              }));
              markRowChecked(row.key);
            },
            style: {
              padding: "6px 8px", borderRadius: "8px",
              border: `1px solid ${COLORS.line}`,
              background: COLORS.bg, color: COLORS.text,
              font: "12px/1.2 system-ui, sans-serif",
              minWidth: "200px", flex: "1 1 200px",
            },
          }),
          h("button", {
            type: "button", style: pageButton,
            onClick: () => {
              setManualValues((current) => ({
                ...current, [row.key]: value,
              }));
              markRowChecked(row.key);
              toggleEditor(row.key);
            },
          }, "Save"));
      }
      return null;
    };
    const labelCell = (row) => h("div", {
      style: { display: "flex", alignItems: "center", gap: "6px",
        fontWeight: 600, minWidth: 0 },
    }, h("span", null, row.label));
    // Add/edit controls live in a dedicated far-right column so manual data
    // entry never clutters the current/proposed comparison itself.
    const rowControl = (row) => {
      if (MULTI_MANUAL_FIELDS.has(row.key)) {
        return h("button", {
          type: "button",
          title: `Add ${row.label.toLowerCase()}`,
          onClick: () => toggleEditor(row.key),
          style: {
            border: `1px solid ${COLORS.line}`, background: COLORS.panel,
            color: COLORS.text, borderRadius: "999px", width: "22px",
            height: "22px", lineHeight: "18px", cursor: "pointer",
            padding: 0, flex: "0 0 auto", fontSize: "15px",
          },
        }, openEditors[row.key] ? "−" : "+");
      }
      if (SCALAR_EDITABLE_FIELDS.has(row.key)) {
        return h("button", {
          type: "button",
          title: `Edit ${row.label.toLowerCase()}`,
          onClick: () => toggleEditor(row.key),
          style: {
            border: "none", background: "transparent", color: COLORS.muted,
            cursor: "pointer", padding: "0 2px", fontSize: "13px",
            lineHeight: 1, flex: "0 0 auto",
          },
        }, "✎");
      }
      return null;
    };
    const currentManualEditor = (row) => {
      if (!MULTI_MANUAL_FIELDS.has(row.key) || row.key === "urls") return null;
      const [value, setValue, placeholder] = currentAddInputFor(row.key);
      const submit = () => addCurrentEntry(row.key, value, setValue);
      return h("div", {
        style: { display: "flex", gap: "6px", alignItems: "center",
          flexWrap: "wrap", marginTop: "6px" },
      },
        h("input", {
          type: "text", value, placeholder,
          onChange: (e) => setValue(e.target.value),
          onKeyDown: (e) => {
            if (e.key === "Enter") submit();
          },
          style: {
            padding: "6px 8px", borderRadius: "8px",
            border: `1px solid ${COLORS.line}`,
            background: COLORS.bg, color: COLORS.text,
            font: "12px/1.2 system-ui, sans-serif",
            minWidth: "200px", flex: "1 1 200px",
          },
        }),
        h("button", {
          type: "button", style: pageButton, onClick: submit,
        }, "Add"));
    };
    const controlCell = (row) => h("div", {
      style: { display: "flex", justifyContent: "flex-end",
        alignItems: "flex-start" },
    }, rowControl(row));
    const valuesCell = (row, side) => {
      const content = side === "proposed"
        ? (candidate ? proposedCell(row) : null)
        : currentCell(row);
      return h("div", { style: S.cell },
        content,
        side === "current" && openCurrentEditors[row.key]
          && currentManualEditor(row),
        side === "proposed" && manualDisplay(row),
        side === "proposed" && openEditors[row.key] && manualEditor(row));
    };

    // The review header shows the active deep search when there is one, with
    // the original filename and its full path underneath.
    const reviewSearch = String(
      preview && (preview.search_title || preview.search_url) || "").trim();
    const reviewFilename = item
      ? (item.file || item.title || `scene ${item.id}`) : "";
    const reviewPath = String(
      (current && current.path)
      || (item && item.path)
      || (preview && preview.scene && preview.scene.path)
      || "").trim();
    const reviewTitle = reviewSearch || reviewFilename;
    const applyQueueState = (state && state.queue_state) || {
      running: Boolean(state && state.queue_running),
      busy: applyJobs.some((job) =>
        job.status === "queued" || job.status === "applying"),
      stuck: false,
    };
    const scrapeQueueState = (state && state.scrape_queue_state) || {
      running: Boolean(state && state.scrape_queue_running),
      busy: applyJobs.some((job) => job.type !== "apply"
        && (job.status === "queued" || job.status === "applying")),
      stuck: false,
    };
    const restartRunner = (lane) => {
      runOperation({ mode: "queue_restart", lane })
        .then(() => refresh())
        .catch((exc) => setError(String(exc && exc.message || exc)));
    };
    const runnerButton = (label, info, lane, pushRight) => {
      const running = Boolean(info && info.running);
      const busy = Boolean(info && info.busy);
      const stuck = Boolean(info && info.stuck);
      // Red only when a job has been applying for five minutes or more. A
      // runner that has exited is SLEEPING (grey); an alive but empty runner is
      // IDLE (green).
      const status = stuck ? "STUCK"
        : !running ? "SLEEPING"
          : busy ? "BUSY" : "IDLE";
      const color = stuck ? COLORS.error
        : !running ? COLORS.muted
          : COLORS.green;
      const title = stuck
        ? `${label} job has been running for over 5 minutes — click to restart`
        : !running
          ? `${label} runner is sleeping`
            + (busy ? " with queued work — it will be restarted automatically"
              : "")
          : busy
            ? `${label} queue is busy`
            : `${label} queue is idle`;
      return h("button", {
        type: "button",
        style: {
          ...pageButton,
          padding: "2px 7px",
          borderRadius: "6px",
          font: "11px/1.2 system-ui, sans-serif",
          marginLeft: pushRight ? "auto" : 0,
          borderColor: color,
          color,
          fontWeight: 600,
          cursor: stuck ? "pointer" : "default",
        },
        title,
        onClick: stuck ? () => restartRunner(lane) : undefined,
      }, `${label} · ${status}`);
    };
    const copyReviewTitle = () => {
      if (reviewTitle) copyFilename(reviewTitle);
    };

    return h("div", { style: { padding: "18px", maxWidth: "1500px", margin: "0 auto" } },
      h("div", {
        style: {
          display: "flex", alignItems: "flex-start",
          justifyContent: "space-between", gap: "10px",
          flexWrap: "wrap", marginBottom: "14px",
        },
      },
        h("div", null,
          h("h2", { style: { margin: 0, color: COLORS.text } }, "Scrape Orchestrator"),
          error && h("div", { style: { ...S.error, marginTop: "6px" } }, error)),
        h("button", {
          type: "button", style: dangerButton,
          disabled: resetting,
          onClick: resetAll,
        }, resetting ? "Resetting…" : "Reset all")),

      h("div", {
        style: {
          display: "flex", gap: "6px", flexWrap: "wrap",
          borderBottom: `1px solid ${COLORS.line}`,
          paddingBottom: "8px", marginBottom: "14px",
        },
      },
        h("button", {
          type: "button",
          style: {
            ...pageButton,
            borderColor: view === "review" ? COLORS.accent : COLORS.line,
            color: view === "review" ? COLORS.accent : COLORS.text,
          },
          onClick: () => setView("review"),
        }, "Review"),
        h("button", {
          type: "button",
          style: {
            ...pageButton,
            borderColor: view === "phases" ? COLORS.accent : COLORS.line,
            color: view === "phases" ? COLORS.accent : COLORS.text,
          },
          onClick: () => setView("phases"),
        }, "Scraper Phases"),
        h("button", {
          type: "button",
          style: {
            ...pageButton,
            borderColor: view === "settings" ? COLORS.accent : COLORS.line,
            color: view === "settings" ? COLORS.accent : COLORS.text,
          },
          onClick: () => setView("settings"),
        }, "Settings"),
        runnerButton("Apply Queue", applyQueueState, "apply", true),
        runnerButton("Scrape Queue", scrapeQueueState, "scrape", false)),

      state && state.scan_warning && h("div", {
        role: "status",
        style: {
          marginBottom: "14px", padding: "9px 12px", borderRadius: "8px",
          border: `1px solid ${COLORS.warn}`,
          background: "rgba(208,162,21,.12)", color: COLORS.text,
          fontSize: "12px", lineHeight: 1.45,
        },
      }, h("strong", null, "Scan results: "), state.scan_warning),

      view === "phases" && h(SettingsTab),

      view === "settings" && h(GeneralSettingsTab),

      view === "review" && h("section", { style: card },
        h("div", {
          style: {
            display: "flex", alignItems: "center", justifyContent: "space-between",
            gap: "10px", flexWrap: "wrap", marginBottom: "10px",
          },
        },
          h("div", { style: { fontWeight: 700, display: "flex",
            alignItems: "center", gap: "8px", minWidth: 0,
            flexWrap: "wrap" } },
            item
              ? h("div", {
                  style: {
                    display: "flex", flexDirection: "column",
                    gap: "2px", minWidth: 0,
                  },
                },
                  h("h1", {
                    role: "button",
                    tabIndex: 0,
                    title: "Copy to clipboard",
                    onClick: copyReviewTitle,
                    onKeyDown: (e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        copyReviewTitle();
                      }
                    },
                    style: {
                      margin: 0, padding: 0,
                      fontSize: "20px", lineHeight: 1.3, fontWeight: 700,
                      color: "inherit", overflowWrap: "anywhere",
                      cursor: "pointer",
                      textDecoration: "underline dotted",
                      textUnderlineOffset: "3px",
                    },
                  }, reviewTitle),
                  reviewSearch && h("div", {
                    style: {
                      ...S.muted, fontSize: "13px", lineHeight: 1.3,
                      overflowWrap: "anywhere",
                    },
                    title: reviewFilename,
                  }, reviewFilename),
                  reviewPath && h("div", {
                    style: {
                      ...S.muted, fontSize: "11px", lineHeight: 1.3,
                      overflowWrap: "anywhere", opacity: 0.85,
                    },
                    title: reviewPath,
                  }, reviewPath))
              : "Review Results",
            item && h(DuckSearchButton, {
              query: item.file || item.title || `scene ${item.id}`,
            }),
            item && (item.status === "applied" || item.status === "ignored")
              && h("span", {
                style: {
                  color: item.status === "applied" ? COLORS.ok : COLORS.muted,
                  border: `1px solid ${item.status === "applied"
                    ? COLORS.ok : COLORS.line}`,
                  borderRadius: "999px", padding: "2px 8px",
                  fontSize: "10px", fontWeight: 700, lineHeight: 1.2,
                  whiteSpace: "nowrap",
                },
              }, item.status === "applied"
                ? (item.kept ? "DONE · KEPT" : "DONE · APPLIED")
                : "DONE · IGNORED"),
            item && jobActionPill(),
            copiedFilename && h("span", {
              style: { ...S.muted, fontSize: "11px", fontWeight: 400 },
            }, "Copied")),
          item && h("div", {
            style: { display: "flex", gap: "6px", alignItems: "center",
              marginLeft: "auto" },
          },
            h("button", {
              type: "button",
              style: { ...navTextButton(index > 0), fontWeight: 600 },
              disabled: index <= 0,
              title: "First item",
              "aria-label": "First item",
              onClick: () => goToIndex(0),
            }, "First"),
            h("button", {
              type: "button",
              style: { ...navTextButton(index > 0), minWidth: "36px",
                textAlign: "center", fontWeight: 600 },
              disabled: index <= 0,
              title: "Previous item",
              "aria-label": "Previous item",
              onClick: () => goToIndex(index - 1),
            }, "←"),
            h("span", { style: { ...S.muted, whiteSpace: "nowrap" } },
              `${index + 1} of ${visibleItems.length}`),
            h("button", {
              type: "button",
              style: {
                ...navTextButton(index < visibleItems.length - 1),
                minWidth: "36px", textAlign: "center",
              },
              disabled: index >= visibleItems.length - 1,
              title: "Next item",
              "aria-label": "Next item",
              onClick: () => goToIndex(index + 1),
            }, "→"),
            h("button", {
              type: "button",
              style: navTextButton(visibleItems.length > 0
                && index < visibleItems.length - 1),
              disabled: visibleItems.length === 0 || index >= visibleItems.length - 1,
              title: "Last item",
              "aria-label": "Last item",
              onClick: () => goToIndex(visibleItems.length - 1),
            }, "Last"),
            h("button", {
              type: "button",
              style: greenButton(canGoToFirstAction),
              disabled: !canGoToFirstAction,
              title: firstUnactionedIndex < 0
                ? "Nothing is awaiting attention"
                : firstUnactionedIndex === index
                  ? "This is the first item awaiting attention"
                  : "Go to the first item awaiting attention",
              "aria-label": "First item to action",
              onClick: () => {
                if (canGoToFirstAction) {
                  goToIndex(firstUnactionedIndex);
                }
              },
            }, "Next (to action)"))),
        visibleItems.length === 0
          ? h("div", { style: S.muted },
              state && (state.status === "running"
                        || state.status === "stopping")
                ? "Scanning… results appear here as each scene finishes."
                : completedItems.length
                  ? (pendingJobs.length
                      ? `No items left to review, with ${pendingJobs.length} `
                        + `${pendingJobs.length === 1 ? "task" : "tasks"} still pending.`
                      : "No items left to review.")
                  : "No pending results. Set a folder below and start a scan.")
          : h("div", null,
              everythingDone && h("div", {
                style: { marginTop: "16px", paddingTop: "14px",
                  borderTop: `1px solid ${COLORS.line}`, ...S.muted },
              }, "Nothing left to review — every item is complete."),
              collapseReview && h("div", {
                style: { marginTop: "16px", paddingTop: "14px",
                  borderTop: `1px solid ${COLORS.line}`, ...S.muted },
              },
                h("div", { style: { fontWeight: 700, fontSize: "14px",
                  color: monitorRunning ? COLORS.warn : COLORS.muted } },
                  monitorMessage),
                h("div", { style: { marginTop: "4px", fontSize: "12px" } },
                  "The review panel stays collapsed until the queue finishes "
                  + "this item.")),
              item && !collapseReview && h("div", { style: { marginTop: "16px", paddingTop: "14px", borderTop: `1px solid ${COLORS.line}` } },
                current && !current.preview
                  ? h("div", { style: S.muted },
                      state && (state.status === "running"
                                || state.status === "stopping")
                        ? "Waiting for this scene to be scanned."
                        : "No stored preview for this scene yet. Run a scan first.",
                      item && h("button", {
                        type: "button",
                        style: { ...pageButton, marginLeft: "8px",
                          padding: "2px 8px", fontSize: "11px" },
                        onClick: () => reloadReview(String(item.id)),
                      }, "Check again"))
                  : current && preview
                  ? h("div", { style: { display: "grid", gridTemplateColumns: "minmax(280px,390px) minmax(0,1fr)", gap: "18px" } },
                      h("div", null,
                        digPhaseLabel && h("div", {
                          style: { fontWeight: 700, marginBottom: "6px",
                            color: COLORS.muted },
                          title: digPhaseTitle || digPhaseLabel,
                        }, digPhaseLabel),
                        h("div", {
                          style: { display: "flex", gap: "6px",
                            alignItems: "center", marginBottom: "6px" },
                        },
                          h("input", {
                            type: "text", value: candidateQuery,
                            placeholder: "Filter candidates by title…",
                            disabled: actionsLocked,
                            onChange: (event) =>
                              filterCandidates(event.target.value),
                            style: {
                              flex: "1 1 auto", minWidth: 0,
                              padding: "6px 9px", borderRadius: "8px",
                              border: `1px solid ${COLORS.line}`,
                              background: COLORS.panel, color: COLORS.text,
                              font: "12px/1.2 system-ui, sans-serif",
                            },
                          })),
                        h("div", {
                          style: { ...S.muted, fontSize: "11px",
                            marginBottom: "6px" },
                        }, `${filteredCandidates.length} candidate(s)`
                          + (candidateNeedle
                            ? ` matching "${candidateQuery.trim()}"` : "")),
                        pageCandidates.map(({ value: cand, position: i }) =>
                          h(CandidateButton, {
                            key: `${cand.scraper}-${i}`,
                            candidate: cand,
                            preview,
                            imageSrc: cachedCandidateImages[
                              candidateImageKey(item && item.id, cand)],
                            active: i === selected,
                            disabled: actionsLocked,
                            onClick: () => choose(i),
                          })),
                        filteredCandidates.length === 0 && h("div", {
                          style: S.muted,
                        }, "No candidates match that keyword."),
                        filteredCandidates.length > CANDIDATES_PER_PAGE && h("div", {
                          style: { display: "flex", alignItems: "center",
                            gap: "6px", marginTop: "6px", flexWrap: "wrap" },
                        },
                          h("button", {
                            type: "button",
                            style: navTextButton(!(actionsLocked
                              || safeCandidatePage <= 0)),
                            disabled: actionsLocked || safeCandidatePage <= 0,
                            onClick: () =>
                              setCandidatePage(safeCandidatePage - 1),
                          }, "Prev"),
                          h("span", {
                            style: { ...S.muted, fontSize: "11px" },
                          }, `${safeCandidatePage * CANDIDATES_PER_PAGE + 1}`
                            + `–${Math.min(filteredCandidates.length,
                              (safeCandidatePage + 1)
                                * CANDIDATES_PER_PAGE)}`
                            + ` of ${filteredCandidates.length}`),
                          h("button", {
                            type: "button",
                            style: navTextButton(!(actionsLocked
                              || safeCandidatePage >= candidatePageCount - 1)),
                            disabled: actionsLocked
                              || safeCandidatePage >= candidatePageCount - 1,
                            onClick: () =>
                              setCandidatePage(safeCandidatePage + 1),
                          }, "Next")),
                        !candidate && h("div", {
                          style: {
                            padding: "10px", marginBottom: "12px",
                            borderRadius: "8px", border: `1px solid ${COLORS.line}`,
                            background: COLORS.panel,
                          },
                        },
                          h("div", { style: { ...S.muted, marginBottom: "8px" } },
                            "No scraper result"),
                          h("div", { style: { display: "flex", flexWrap: "wrap",
                            gap: "6px", alignItems: "center",
                            marginBottom: "4px", fontSize: "12px" } },
                            h("a", {
                              href: `/scenes/${item.id}`,
                              target: "_blank",
                              rel: "noopener",
                              style: { color: COLORS.accent },
                            }, "Open in Stash")),
                          h(Thumb, {
                            src: shownThumbSrc,
                            label: "Current scene",
                            previewSrc: `/scene/${item.id}/preview`,
                            placeholder: takingThumb
                              ? "Generating new thumbnail…"
                              : "No image yet",
                          }),
                          h("button", {
                            type: "button",
                            disabled: takingThumb || actionsLocked,
                            onClick: takeThumbnail,
                            title: "Regenerate the scene thumbnail from the video",
                            style: {
                              marginTop: "4px", padding: 0,
                              background: "transparent", border: "none",
                              color: takingThumb ? COLORS.muted : COLORS.accent,
                              cursor: takingThumb ? "wait" : "pointer",
                              fontSize: "12px", textDecoration: "underline",
                            },
                          }, takingThumb
                            ? "Taking new thumbnail…"
                            : thumbPending
                              ? "Check thumbnail status"
                              : "Take new thumbnail"),
                          thumbnailPendingNote,
                          h("div", { style: { ...S.muted, marginTop: "8px" } },
                            current.preview
                              ? "No scraper result for this scene."
                              : "No stored preview for this scene — run the scan again to retry."),
                        ),
                          h("div", {
                            style: { borderTop: `1px solid ${COLORS.line}`,
                              marginTop: "14px" },
                          }),
                          h("div", {
                            style: { display: "flex", flexDirection: "column",
                              gap: "6px", marginTop: "12px" },
                          },
                            h("span", { style: { ...S.muted,
                              whiteSpace: "nowrap" } },
                              "New Search Terms or Scrape URL"),
                            h("div", {
                              style: { display: "flex", gap: "8px",
                                alignItems: "center" },
                            },
                              h("input", {
                                type: "text", value: searchQuery,
                                placeholder: "Filename, title or URL…",
                                disabled: actionsLocked,
                                onChange: (e) => setSearchQuery(e.target.value),
                                onKeyDown: (e) => {
                                  if (e.key === "Enter") deepSearch();
                                },
                                style: {
                                  flex: "1 1 auto", minWidth: 0,
                                  padding: "7px 9px", borderRadius: "8px",
                                  border: `1px solid ${COLORS.line}`,
                                  background: COLORS.panel, color: COLORS.text,
                                  font: "13px/1.2 system-ui, sans-serif",
                                },
                              }),
                              h("button", {
                                type: "button",
                                style: greenButton(!(actionsLocked || !current
                                  || !searchQuery.trim())),
                                whiteSpace: "nowrap",
                                disabled: actionsLocked || !current
                                  || !searchQuery.trim(),
                                onClick: deepSearch,
                              }, "Search Again"))),
                      ),
                      h("div", null,
                        h("div", null,
                          preview.filename_only && h("div", {
                            style: { ...S.muted, marginBottom: "8px" },
                          }, "Filename-only scan — existing metadata is shown here "
                            + "but will be replaced on apply."),
                          h("div", { style: { fontWeight: 700, marginBottom: "8px" } }, "Proposed changes"),
                          h("div", {
                            style: { ...fieldRow,
                              gridTemplateColumns:
                                "26px 110px minmax(0,1fr) minmax(0,1fr) 34px" },
                          },
                            h("span"), h("span", { style: { fontWeight: 600 } }, "Field"),
                            h("span", { style: S.muted }, "Current"),
                            h("span", null, "Proposed"),
                            h("span")),
                          candidate && h("div", {
                            style: { ...fieldRow,
                              gridTemplateColumns:
                                "26px 110px minmax(0,1fr) minmax(0,1fr) 34px" },
                          },
                            h("input", {
                              type: "checkbox",
                              checked: coverChoice === "scraper",
                              disabled: actionsLocked,
                              onChange: (e) => setCoverChoice(e.target.checked ? "scraper" : "current"),
                            }),
                            h("span", { style: { fontWeight: 600 } }, "Cover"),
                            h("div", { style: S.cell },
                              h("div", {
                                style: {
                                  display: "flex", flexWrap: "wrap", gap: "6px",
                                  alignItems: "center", marginBottom: "4px",
                                  fontSize: "12px",
                                },
                              },
                                h("a", {
                                  href: `/scenes/${item.id}`,
                                  target: "_blank",
                                  rel: "noopener",
                                  style: { color: COLORS.accent },
                                }, "Open in Stash"),
                                ((preview.scene || {}).stash_ids || []).map((stash, index) => {
                                  const endpoint = String(stash.endpoint || "");
                                  const label = /stashdb/i.test(endpoint) ? "StashDB"
                                    : /theporndb/i.test(endpoint) ? "ThePornDB"
                                    : (endpoint.replace(/^https?:\/\//, "").split("/")[0] || "Stash-box");
                                  return h("span", {
                                    key: `${endpoint}:${stash.stash_id || index}`,
                                    title: `${endpoint} ${stash.stash_id || ""}`.trim(),
                                    style: {
                                      display: "inline-flex", alignItems: "center",
                                      padding: "3px 8px", borderRadius: "999px",
                                      border: `1px solid ${COLORS.accent}`,
                                      color: COLORS.accent, fontSize: "11px",
                                    },
                                  }, label);
                                })),
                              h(Thumb, {
                                src: shownThumbSrc,
                                label: "Current scene",
                                previewSrc: `/scene/${item.id}/preview`,
                                selected: coverChoice === "current",
                                onClick: actionsLocked
                                  ? undefined : () => setCoverChoice("current"),
                                placeholder: takingThumb
                                  ? "Generating new thumbnail…"
                                  : "No image yet",
                              }),
                              h("button", {
                                type: "button",
                                disabled: takingThumb || actionsLocked,
                                onClick: takeThumbnail,
                                title: "Regenerate the scene thumbnail from the video",
                                style: {
                                  marginTop: "4px", padding: 0,
                                  background: "transparent", border: "none",
                                  color: takingThumb ? COLORS.muted : COLORS.accent,
                                  cursor: takingThumb ? "wait" : "pointer",
                                  fontSize: "12px", textDecoration: "underline",
                                },
                              }, takingThumb
                                ? "Taking new thumbnail…"
                                : thumbPending
                                  ? "Check thumbnail status"
                                  : "Take new thumbnail"),
                              thumbnailPendingNote),
                            h("div", { style: S.cell },
                              externalUrl && h("div", {
                                style: { marginBottom: "4px", fontSize: "12px" },
                              },
                                h("a", {
                                  href: externalUrl,
                                  target: "_blank",
                                  rel: "noopener noreferrer",
                                  style: { color: COLORS.accent },
                                }, "Open external site")),
                              h(Thumb, {
                                src: candidateImage,
                                label: `Scraper: ${scraperLabel(candidate, preview)}`,
                                selected: coverChoice === "scraper",
                                onClick: actionsLocked
                                  ? undefined : () => setCoverChoice("scraper"),
                              })),
                            h("span")),
                          rows.map((row, i) => h("div", {
                            key: row.key,
                            style: { ...fieldRow,
                              borderBottom: i === rows.length - 1
                                ? "none" : fieldRow.borderBottom,
                              gridTemplateColumns:
                                "26px 110px minmax(0,1fr) minmax(0,1fr) 34px" },
                          },
                            h("input", {
                              type: "checkbox",
                              disabled: actionsLocked,
                              checked: row.checked
                                || (row.key === "tags" && deleteTags.length > 0)
                                || (row.key === "performers" && deletePerformers.length > 0)
                                || (row.key === "urls" && deleteUrls.length > 0),
                              onChange: (e) => {
                                if (!e.target.checked) {
                                  if (row.key === "tags") setDeleteTags([]);
                                  if (row.key === "performers") setDeletePerformers([]);
                                  if (row.key === "urls") setDeleteUrls([]);
                                }
                                const next = rows.slice();
                                next[i] = { ...row, checked: e.target.checked };
                                setRows(next);
                              },
                            }),
                            labelCell(row),
                            valuesCell(row, "current"),
                            valuesCell(row, "proposed"),
                            controlCell(row))),
                          h("div", {
                            style: { ...fieldRow, borderBottom: "none",
                              gridTemplateColumns:
                                "26px 110px minmax(0,1fr) minmax(0,1fr) 34px" },
                          },
                            h("span"),
                            h("span", { style: { fontWeight: 600 } },
                              "Organised"),
                            h("span", { style: { ...S.cell, ...S.muted } },
                              alreadyOrganized ? "Yes" : "No"),
                            h("label", {
                              style: { display: "flex", gap: "6px",
                                alignItems: "center", ...S.cell },
                            },
                              h("input", {
                                type: "checkbox", checked: markOrganized,
                                disabled: actionsLocked || alreadyOrganized,
                                onChange: (e) =>
                                  setMarkOrganized(e.target.checked),
                              }),
                              h("span", { style: S.muted },
                                "Tick to organise this scene after applying"),
                              h(OrganizedHint, { organized: alreadyOrganized })),
                            h("span")),
                          candidate && nothingToChange && h("div", {
                            style: { ...S.muted, marginTop: "12px" },
                          }, "Nothing to review — everything already matches."),
                          !candidate && !hasReviewChanges && h("div", {
                            style: { ...S.muted, marginTop: "12px" },
                          }, "No scraper result — use the + and edit controls, "
                            + "or Next Scrape Phase or run a Deep search."),
                          h("div", { style: { display: "flex", justifyContent: "space-between", alignItems: "center", gap: "8px", marginTop: "16px", paddingTop: "14px", borderTop: `1px solid ${COLORS.line}`, flexWrap: "wrap" } },
                            h("div", { style: { display: "flex", gap: "8px", flexWrap: "wrap" } },
                            h("button", {
                              type: "button", style: dangerButton,
                              disabled: actionsLocked || clearing || keeping,
                              title: "Remove scene metadata but keep Jellyfin "
                                + "links, fingerprints and generated previews",
                              onClick: clearCurrentData,
                            }, clearing ? "Clearing…" : "Clear current data"),
                            h("button", {
                              type: "button",
                              style: { ...pageButton,
                                background: COLORS.error,
                                borderColor: COLORS.error,
                                color: "#fff", fontWeight: 600 },
                              disabled: actionsLocked,
                              title: "Delete the scene from Stash",
                              onClick: () => setDeleteOpen(true),
                            }, "Delete scene")),
                            h("div", { style: { display: "flex", gap: "8px", flexWrap: "wrap" } },
                              item && jobActionPill(),
                              item && item.status === "ignored" && h("button", {
                                type: "button", style: greenButton(!actionsLocked),
                                disabled: actionsLocked,
                                title: "Put this scene back into the pending review list",
                                onClick: returnToReview,
                              }, returning ? "Returning…" : "Return to review"),
                              h("button", {
                                type: "button",
                                style: blueTextButton(!(actionsLocked || keeping
                                  || itemApplied)),
                                disabled: actionsLocked || keeping || itemApplied,
                                title: "Keep the current metadata (including any "
                                  + "edits in the Current column) without applying a "
                                  + "scraper result",
                                onClick: keepCurrent,
                              }, keeping ? "Keeping…" : "Keep Current"),
                              h("button", {
                                type: "button",
                                style: blueTextButton(!(actionsLocked || keeping)),
                                disabled: actionsLocked || keeping,
                                onClick: ignoreItem }, ignoring ? "Ignoring…" : "Ignore"),
                              h("button", {
                                type: "button",
                                style: darkBlueButton(!(actionsLocked || keeping
                                  || !current || !canDig)),
                                disabled: actionsLocked || keeping || !current
                                  || !canDig,
                                title: canDig ? digPhaseTitle
                                  : "No more scrape phases left",
                                onClick: digDeeper,
                              }, currentDeepenJob
                                ? (currentDeepenJob.status === "applying"
                                    ? "Scraping…" : "Scrape queued")
                                : canDig && digPhaseCount > 0
                                  ? `Next Scrape Phase (${digPhaseNumber}`
                                    + `/${digPhaseCount})`
                                  : "Next Scrape Phase"),
                              h("button", { type: "button", style:
                                alreadyApplied ? greenButton(!actionsLocked)
                                  : keeping || applying || currentJob
                                    || currentDeepenJob || itemApplied
                                    ? S.button
                                    : !hasReviewChanges && !canMarkOrganized
                                      ? (canAdvance
                                          ? greenButton(true)
                                          : { ...S.button, cursor: "not-allowed" })
                                      : S.primary,
                                disabled: alreadyApplied ? actionsLocked
                                  : keeping || applying || Boolean(currentJob)
                                    || Boolean(currentDeepenJob) || itemApplied
                                    || (!hasReviewChanges && !canMarkOrganized
                                      && !canAdvance),
                                onClick: alreadyApplied ? returnToReview
                                  : canMarkOrganized
                                    ? () => apply({ organizedOnly: true })
                                    : () => apply(),
                              },
                                currentJob
                                  ? (currentJob.status === "applying"
                                      ? "Applying…" : "Queued")
                                  : applying
                                    ? (applyingLabel || "Applying…")
                                  : currentDeepenJob
                                    ? (currentDeepenJob.status === "applying"
                                        ? "Scraping…" : "Scrape queued")
                                  : alreadyApplied
                                    ? (returning ? "Returning…" : "Return to review")
                                  : canMarkOrganized ? "MARK ORGANISED"
                                  : !hasReviewChanges
                                    ? (isLastItem ? "Previous" : "Next")
                                  : "Apply Proposed"))))),
                        h("div", { style: { gridColumn: "1 / -1" } },
                          historyBlock,
                          applyHistoryBlock))
                  : h("div", { style: S.muted }, "Loading preview…")))),
      deleteOpen && h("div", {
        style: S.overlay,
        onMouseDown: (e) => {
          if (e.target === e.currentTarget && !deleting) setDeleteOpen(false);
        },
      },
        h("div", {
          style: { ...S.modal, width: "min(520px, 94vw)" },
          onMouseDown: (e) => e.stopPropagation(),
        },
          h("div", { style: S.header },
            h("div", { style: { fontWeight: 700, fontSize: "15px" } },
              "Delete scene?"),
            h("button", {
              type: "button", style: pageButton, disabled: deleting,
              onClick: () => setDeleteOpen(false),
            }, "Close")),
          h("div", { style: S.body },
            h("div", { style: { marginBottom: "12px" } },
              item && (item.file || item.title || `scene ${item.id}`)),
            h("label", {
              style: { display: "flex", gap: "8px", alignItems: "center",
                marginBottom: "8px" },
            },
              h("input", {
                type: "checkbox", checked: deleteFile,
                onChange: (e) => setDeleteFile(e.target.checked),
              }),
              "Delete the file from disk"),
            h("label", {
              style: { display: "flex", gap: "8px", alignItems: "center",
                marginBottom: "8px" },
            },
              h("input", {
                type: "checkbox", checked: deleteGenerated,
                onChange: (e) => setDeleteGenerated(e.target.checked),
              }),
              "Delete generated files (sprites, previews, …)"),
            deleteError && h("div", {
              style: { ...S.error, marginBottom: "8px" },
            }, deleteError),
            h("div", {
              style: { display: "flex", justifyContent: "flex-end",
                gap: "8px", marginTop: "14px" },
            },
              h("button", {
                type: "button", style: pageButton, disabled: deleting,
                onClick: () => setDeleteOpen(false),
              }, "Cancel"),
              h("button", {
                type: "button",
                style: { ...S.primary, background: COLORS.error,
                  borderColor: COLORS.error },
                disabled: deleting,
                onClick: deleteCurrentScene,
              }, deleting ? "Deleting…" : "Delete scene"))))),
      view === "review" && (scanBusy || pending.length > 0 || queueRows.length > 0) && h("section", { style: card },
        h("div", {
          style: { display: "flex", alignItems: "center",
            justifyContent: "space-between", gap: "8px", marginBottom: "10px" },
        },
          h("div", { style: { fontWeight: 700 } },
            "Current Queue",
            h("span", {
              style: { ...S.muted, fontWeight: 400, marginLeft: "8px" },
            }, `${completedItems.length}/${reviewableItems.length} reviewed`)),
          applyJobs.some((job) => job.status === "queued") && h("button", {
            type: "button",
            style: { ...pageButton, padding: "3px 8px" },
            onClick: () => startQueue(true),
          }, "Process queue")),
        scanBusy && h("div", {
          style: { display: "flex", alignItems: "center", gap: "8px",
            marginBottom: "8px", fontSize: "11px", color: COLORS.muted },
          title: Object.entries(counts).map(([k, v]) => `${k}: ${v}`)
            .join(" · "),
        },
          h("span", { style: { whiteSpace: "nowrap" } },
            `${state.status === "stopping" ? "Stopping" : "Scanning"} `
            + `${state.scanned || 0}/${state.total || 0}`),
          h("div", {
            style: { flex: "1 1 80px", minWidth: "60px", height: "4px",
              background: COLORS.line, borderRadius: "2px",
              overflow: "hidden" },
          },
            h("div", { style: { height: "100%",
              width: `${progress * 100}%`,
              background: COLORS.accent } })),
          h("button", {
            type: "button",
            style: { ...pageButton, padding: "2px 6px", fontSize: "11px" },
            title: state.status === "stopping"
              ? "Click again to force stop" : "Stop scan",
            onClick: async () => {
              setStopping(true);
              try {
                await runOperation({ mode: "scan_stop" });
                await refresh();
              } catch (exc) {
                setError(String(exc && exc.message || exc));
                setStopping(false);
              }
            },
          }, (stopping || state.status === "stopping")
            ? "STOPPING" : "Stop")),
        h("div", {
          style: { display: "flex", gap: "6px", flexWrap: "wrap",
            alignItems: "center", marginBottom: "8px" },
        },
          h("button", {
            type: "button",
            style: historyFilterButton(
              historyFilter === "all", COLORS.accent),
            onClick: () => setHistoryFilter("all"),
          }, `All (${queueRows.length})`),
          h("button", {
            type: "button",
            style: historyFilterButton(
              historyFilter === "pending", COLORS.warn),
            onClick: () => setHistoryFilter("pending"),
          }, `Pending (${pendingQueueCount})`),
          h("button", {
            type: "button",
            style: historyFilterButton(
              historyFilter === "applied", COLORS.ok),
            onClick: () => setHistoryFilter("applied"),
          }, `Applied (${appliedCount})`),
          keptCount > 0 && h("button", {
            type: "button",
            style: historyFilterButton(
              historyFilter === "kept", COLORS.green),
            onClick: () => setHistoryFilter("kept"),
          }, `Kept Current (${keptCount})`),
          h("button", {
            type: "button",
            style: historyFilterButton(
              historyFilter === "ignored", COLORS.muted),
            onClick: () => setHistoryFilter("ignored"),
          }, `Ignored (${ignoredCount})`),
          deletedCount > 0 && h("button", {
            type: "button",
            style: historyFilterButton(
              historyFilter === "deleted", COLORS.error),
            onClick: () => setHistoryFilter("deleted"),
          }, `Deleted (${deletedCount})`),
          h("input", {
            type: "text", value: historyQuery,
            placeholder: "Filter queue…",
            onChange: (e) => setHistoryQuery(e.target.value),
            style: {
              flex: "1 1 220px", minWidth: 0, boxSizing: "border-box",
              padding: "6px 9px",
              borderRadius: "8px", border: `1px solid ${COLORS.line}`,
              background: COLORS.panel, color: COLORS.text,
              font: "12px/1.2 system-ui, sans-serif",
            },
          })),
        filteredHistory.length === 0
          ? h("div", { style: S.muted }, queueRows.length === 0
              ? "Nothing in the queue yet." : "No matching queue rows.")
          : h("table", {
          style: {
            width: "100%", borderCollapse: "collapse", fontSize: "12px",
            tableLayout: "fixed",
          },
        },
          h("thead", null, h("tr", null,
            h("th", { style: { ...historyHead, width: "90px" } }, "Action"),
            h("th", { style: historyHead }, "Filename"),
            h("th", { style: { ...historyHead, width: "130px" } }, "Status"),
            h("th", { style: { ...historyHead, width: "150px",
              textAlign: "right" } }, ""))),
          h("tbody", null,
            filteredHistory.map((row) => {
              const detail = queueRowDetail(row);
              return h("tr", { key: row.key },
              h("td", { style: historyCell },
                h("span", {
                  style: historyPill(historyActionColor(row.action)),
                }, row.action)),
              h("td", {
                style: { ...historyCell, overflow: "hidden" },
              },
                h("div", {
                  title: row.filename,
                  style: { overflow: "hidden", textOverflow: "ellipsis",
                    whiteSpace: "nowrap" },
                }, row.filename),
                detail.value && h("div", {
                  title: `${detail.label}: ${detail.value}`,
                  style: { marginTop: "2px", fontSize: "11px",
                    color: COLORS.muted, overflow: "hidden",
                    textOverflow: "ellipsis", whiteSpace: "nowrap" },
                }, `${detail.label}: `,
                  detail.isUrl
                    ? h("a", {
                        href: detail.value, target: "_blank",
                        rel: "noopener noreferrer",
                        style: { color: COLORS.accent },
                      }, detail.value)
                    : detail.value)),
              h("td", { style: historyCell },
                h("span", {
                  title: row.error
                    || (row.warnings && row.warnings.length
                      ? row.warnings.join("\n") : ""),
                  style: historyPill(historyStatusColor(row.status)),
                }, row.status),
                row.warnings && row.warnings.length > 0 && h("span", {
                  title: row.warnings.join("\n"),
                  style: { marginLeft: "6px", color: COLORS.warn,
                    cursor: "help", fontWeight: 700 },
                }, "⚠"),
                row.error && h("div", {
                  title: row.error,
                  style: {
                    color: COLORS.error, fontSize: "11px", lineHeight: "1.3",
                    marginTop: "2px", cursor: "help",
                    overflow: "hidden", textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  },
                }, row.error)),
              h("td", {
                style: { ...historyCell, textAlign: "right",
                  whiteSpace: "nowrap" },
              },
                (row.status === "Applied" || row.status === "Kept")
                  && h("button", {
                  type: "button",
                  disabled: Boolean(undoingId),
                  style: { ...historyTextButton(COLORS.error),
                    marginRight: "8px" },
                  title: row.status === "Kept"
                    ? "Undo this Keep Current pass and return the scene to review"
                    : "Restore the metadata from before the last apply",
                  onClick: () => undoApply(row.sceneId),
                }, undoingId === String(row.sceneId) ? "Undoing…" : "Undo"),
                row.job && row.job.status === "error" && h("a", {
                  href: "#",
                  onClick: async (e) => {
                    e.preventDefault();
                    try {
                      await runOperation({
                        mode: "queue_retry", key: row.job.key,
                      });
                      startQueue();
                      await refresh();
                    } catch (exc) {
                      setError(String(exc && exc.message || exc));
                    }
                  },
                  title: row.error || "Retry this job",
                  style: { color: COLORS.accent, textDecoration: "underline",
                    marginRight: "10px" },
                }, "Retry"),
                row.status !== "Deleted" && row.status !== "Deleting"
                  && h("button", {
                    type: "button",
                    style: historyTextButton(COLORS.green),
                    onClick: () => goToHistoryItem(row),
                  }, "Go To Item")));
            }))),
      ),
      view === "review" && h("section", { style: card },
        h("div", { style: { fontWeight: 700, marginBottom: "10px" } }, "Scan folder"),
        h("div", { style: { display: "flex", gap: "14px", alignItems: "end", flexWrap: "wrap" } },
          h("label", null, "Scope",
            h("select", {
              value: scope, onChange: (e) => setScope(e.target.value),
              style: { display: "block", marginTop: "4px", padding: "6px" },
            },
              h("option", { value: "unorganized" }, "Unorganized (organized = No)"),
              h("option", { value: "missing" }, "Missing metadata"),
              h("option", { value: "all" }, "All scenes"))),
          h(FolderBrowser, { value: folder, onChange: setFolder }),
          h("label", null, "Limit",
            h("input", {
              type: "number", min: 1, max: 200, value: limit,
              onChange: (e) => setLimit(Number(e.target.value) || 1),
              style: { display: "block", marginTop: "4px", padding: "6px", width: "100px" },
            })),
          h("label", {
            style: { display: "flex", gap: "6px", alignItems: "center",
              marginBottom: "6px" },
          },
            h("input", {
              type: "checkbox", checked: deepScan,
              onChange: (e) => setDeepScan(e.target.checked),
            }),
            "Deep Scan"),
          h("label", {
            style: { display: "flex", gap: "6px", alignItems: "center",
              marginBottom: "6px" },
          },
            h("input", {
              type: "checkbox", checked: ignoreExistingMetadata,
              onChange: (e) => setIgnoreExistingMetadata(e.target.checked),
            }),
            "Ignore existing metadata"),
          h("label", {
            style: { display: "flex", gap: "6px", alignItems: "center",
              marginBottom: "6px" },
          },
            h("input", {
              type: "checkbox", checked: filenameOnly,
              onChange: (e) => setFilenameOnly(e.target.checked),
            }),
            "Use filename ONLY"),
          state && state.status === "stopped" && h("button", {
            type: "button", style: pageButton,
            onClick: resume,
            title: "Continue the previous scan order, skipping finished scenes",
          }, "Resume last scan"),
          h("button", {
            type: "button",
            style: scanBusy
              ? { ...S.button, opacity: 0.7, cursor: "default" }
              : S.primary,
            disabled: scanBusy,
            onClick: start,
          }, !state ? "Start scan"
            : state.status === "stopping" ? "STOPPING"
            : scanBusy ? "SCANNING" : "Start scan")),
        error && h("div", { style: { ...S.error, marginTop: "10px" } }, error)),
    );
  }

  function BulkLauncher() {
    const [visible, setVisible] = React.useState(
      /^\/scenes\/?$/.test(window.location.pathname));
    const [open, setOpen] = React.useState(false);

    React.useEffect(() => {
      const update = () => setVisible(/^\/scenes\/?$/.test(window.location.pathname));
      const openHandler = () => setOpen(true);
      if (api.Event && typeof api.Event.addEventListener === "function") {
        api.Event.addEventListener("stash:location", update);
      }
      window.addEventListener("scrape-orchestrator:open", openHandler);
      update();
      return () => {
        if (api.Event && typeof api.Event.removeEventListener === "function") {
          api.Event.removeEventListener("stash:location", update);
        }
        window.removeEventListener("scrape-orchestrator:open", openHandler);
      };
    }, []);

    if (!visible) return null;
    return open ? h(BulkReview, { fullPage: true, onClose: () => setOpen(false) }) : null;
  }

  api.patch.after("ScenePage", function (props, _next, result) {
    const sceneId = sceneIdFromProps(props);
    if (!sceneId) return result;
    return h(React.Fragment, null, result,
      h(ScrapePanel, { key: sceneId, sceneId }));
  });

  let hasPage = false;
  if (api.register && typeof api.register.route === "function") {
    function OrchestratorPage() {
      return h(OrchestratorErrorBoundary, null, h(BulkPage));
    }
    try {
      api.register.route(PAGE_PATH, OrchestratorPage);
      hasPage = true;
    } catch (_) {
      hasPage = false;
    }
  }

  if (!hasPage && api.ReactDOM && typeof api.ReactDOM.render === "function") {
    const root = document.createElement("div");
    root.id = "scrape-orchestrator-bulk-root";
    document.body.appendChild(root);
    api.ReactDOM.render(h(BulkLauncher), root);
  }

  // Top-nav entry, like Tasks Toolkit: always available, keeps Stash chrome.
  function ensureNavEntry() {
    const bar = document.querySelector(".top-nav .navbar-buttons");
    if (!bar || bar.querySelector(".scrape-orchestrator-nav")) return;
    const stats = bar.querySelector('a[href="/stats"]') || bar.querySelector('a[href$="/stats"]');
    let before = stats;
    while (before && before.parentNode && before.parentNode !== bar) before = before.parentNode;
    if (!before || before.parentNode !== bar) before = null;
    const link = document.createElement("a");
    link.href = PAGE_PATH;
    link.className = "nav-utility scrape-orchestrator-nav";
    link.title = "Scrape Orchestrator";
    link.setAttribute("aria-label", "Scrape Orchestrator");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "minimal d-flex align-items-center h-100 btn btn-primary";
    button.textContent = "Scrape";
    link.appendChild(button);
    link.addEventListener("click", (ev) => {
      if (ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.button) return;
      ev.preventDefault();
      navigate(PAGE_PATH);
    });
    bar.insertBefore(link, before);
  }
  ensureNavEntry();

  // Add "Scrape preview" to the scene page operation menu (hamburger).
  function ensureSceneOperationMenu() {
    if (!/^\/scenes\/\d+/.test(window.location.pathname)) return;
    const toggle = document.querySelector("#operation-menu");
    if (!toggle) return;
    const container = toggle.closest(".dropdown") || toggle.parentElement;
    if (!container) return;
    const menu = container.querySelector(".dropdown-menu");
    if (!menu || menu.querySelector(".scrape-orchestrator-scene-preview")) {
      return;
    }
    const item = document.createElement("button");
    item.type = "button";
    item.className = "dropdown-item bg-secondary text-white "
      + "scrape-orchestrator-scene-preview";
    item.textContent = "Scrape preview";
    item.addEventListener("click", (ev) => {
      ev.preventDefault();
      const match = window.location.pathname.match(/^\/scenes\/(\d+)/);
      if (!match) return;
      container.classList.remove("show");
      menu.classList.remove("show");
      toggle.setAttribute("aria-expanded", "false");
      window.dispatchEvent(new CustomEvent(
        "scrape-orchestrator:open-preview",
        { detail: { sceneId: match[1] } }));
    });
    menu.appendChild(item);
  }

  // Put an entry in the Scenes list toolbar, beside Scene Toolkit's entry.
  function ensureToolbarEntry() {
    if (!/^\/scenes\/?$/.test(window.location.pathname)) return;
    const bar = document.querySelector(".filtered-list-toolbar");
    if (!bar || bar.querySelector(".scrape-orchestrator-entries")) return;
    const group = document.createElement("span");
    group.className = "scrape-orchestrator-entries";
    group.style.display = "inline-flex";
    group.style.gap = "6px";
    group.style.marginLeft = "6px";
    const open = (ev) => {
      if (hasPage) {
        if (ev && (ev.ctrlKey || ev.metaKey || ev.shiftKey)) {
          window.open(PAGE_PATH, "_blank", "noopener");
        } else {
          navigate(PAGE_PATH);
        }
        return;
      }
      window.dispatchEvent(new CustomEvent("scrape-orchestrator:open"));
    };
    const main = document.createElement("button");
    main.type = "button";
    main.className = "btn btn-secondary scrape-orchestrator-entry";
    main.textContent = "Scrape Orchestrator";
    main.title = "Scan scenes in the background and review scrape previews";
    main.addEventListener("click", open);
    group.appendChild(main);
    bar.appendChild(group);
  }
  // Brief visual feedback for every button/clickable control, including the
  // ones rendered by React after this script runs.
  function installClickFeedback() {
    if (window.__ScrapeOrchestratorClickFeedback) return;
    window.__ScrapeOrchestratorClickFeedback = true;
    const style = document.createElement("style");
    style.textContent = `
      .so-clicked {
        transform: translateY(1px) scale(.97) !important;
        filter: brightness(1.35) !important;
        transition: transform .08s ease, filter .08s ease !important;
      }
    `;
    document.head.appendChild(style);
    document.addEventListener("click", (event) => {
      const node = event.target && event.target.closest
        ? event.target.closest("button, [role='button']")
        : null;
      if (!node || node.disabled) return;
      node.classList.add("so-clicked");
      window.setTimeout(() => node.classList.remove("so-clicked"), 240);
    }, true);
  }

  ensureToolbarEntry();
  ensureNavEntry();
  ensureSceneOperationMenu();
  installClickFeedback();
  setInterval(() => {
    ensureNavEntry();
    ensureToolbarEntry();
    ensureSceneOperationMenu();
  }, 1000);
  if (api.Event && typeof api.Event.addEventListener === "function") {
    api.Event.addEventListener("stash:location", () => {
      ensureToolbarEntry();
      ensureSceneOperationMenu();
    });
  }
})();