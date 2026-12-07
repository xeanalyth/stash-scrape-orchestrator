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
      display: "flex", gap: "10px", alignItems: "baseline", width: "100%",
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

  function fieldRows(current, candidate, includeAll = false) {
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
    const add = (key, label, currentValue, proposedValue, kind) => {
      if (!includeAll && sameValue(currentValue, proposedValue)) return;
      rows.push({
        key, label, kind: kind || "text",
        current: formatValue(key, currentValue),
        proposed: formatValue(key, proposedValue),
        // Don't replace an existing value with nothing just because the
        // scraper returned no data for this field.  Empty/empty rows are
        // shown for editing but start unticked.
        checked: !sameValue(currentValue, proposedValue)
          && !(isEmptyValue(proposedValue) && !isEmptyValue(currentValue)),
      });
    };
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
    const addMeta = (key, label, currentValue, proposedValue, checked) => {
      if (!includeAll && isEmptyValue(currentValue) && isEmptyValue(proposedValue)) return;
      // A scraper that returns no tags/performers may still mean the old ones
      // should be replaced.  Tick those rows automatically so the reviewer
      // sees that applying will clear the existing list.
      const replaceEmpty = (key === "tags" || key === "performers")
        && !isEmptyValue(currentValue) && isEmptyValue(proposedValue);
      rows.push({
        key, label, kind: "meta",
        current: formatValue(key, currentValue),
        proposed: formatValue(key, proposedValue),
        checked: replaceEmpty || (Boolean(checked) && !(
          isEmptyValue(proposedValue) && !isEmptyValue(currentValue))),
      });
    };
    // Include a proposed studio by default.  Keeping the studio ticked even
    // when it already matches avoids a scrape that silently leaves an empty
    // studio in place; reviewers can still untick the row or exclude the pill.
    const hasProposedStudio = !isEmptyValue(
      candidate.studio && candidate.studio.name);
    // Title is useful to see even when it already matches.
    rows.push({
      key: "title", label: "Title", kind: "text",
      current: formatValue("title", current.title),
      proposed: formatValue("title", candidate.title),
      checked: !sameValue(current.title, candidate.title)
        && !(isEmptyValue(candidate.title) && !isEmptyValue(current.title)),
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
        checked: newUrls.length > 0,
      });
    }
    addMeta("studio", "Studio", current.studio && current.studio.name,
            candidate.studio && candidate.studio.name, hasProposedStudio);
    addMeta("performers", "Performers", current.performers, candidate.performers,
            hasNewEntity(current.performers, candidate.performers));
    addMeta("tags", "Tags", current.tags,
            candidate.tag_matches || candidate.tags,
            hasNewEntity(current.tags, candidate.tag_matches || candidate.tags));
    return rows;
  }

  function Thumb({ src, label, selected, onClick, previewSrc }) {
    const [failed, setFailed] = React.useState(false);
    const [hovered, setHovered] = React.useState(false);
    const [videoFailed, setVideoFailed] = React.useState(false);
    React.useEffect(() => { setVideoFailed(false); }, [previewSrc]);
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
            }, src ? "Image unavailable" : "No image yet"));
  }

  function UrlLine({ url, matched, isNew, muted, deleted }) {
    const color = deleted ? COLORS.error
      : matched ? COLORS.ok : muted ? COLORS.muted : COLORS.text;
    return h("div", {
      title: url,
      style: {
        overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
        color, padding: "1px 0",
        textDecoration: deleted ? "line-through" : "none",
        opacity: deleted ? 0.7 : 1,
      },
    },
      url,
      isNew && h("span", {
        style: { color: COLORS.warn, fontSize: "10px", fontWeight: 700, marginLeft: "6px" },
      }, "NEW"));
  }

  function Pill({ label, kind, detail, excluded, onClick }) {
    const isDelete = kind === "delete";
    const isPlain = kind === "plain";
    const baseColor = isDelete ? COLORS.error
      : isPlain ? COLORS.muted
      : kind === "create" || kind === "new" ? COLORS.warn
      : kind === "banned" ? COLORS.error
      : kind === "none" ? COLORS.muted : COLORS.ok;
    const color = excluded ? COLORS.muted : baseColor;
    const badge = isDelete ? "DELETE"
      : isPlain ? ""
      : kind === "new" ? "NEW"
      : kind === "create" ? "will create"
      : kind === "banned" ? "banned"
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

  function CandidateButton({ candidate, active, onClick }) {
    const title = candidate.title || "(no title)";
    const performers = (candidate.performers || []).map((p) => p.name).join(", ");
    return h("button", {
      type: "button",
      onClick,
      style: active ? { ...S.candidate, ...S.candidateActive } : S.candidate,
    },
      h("span", { style: { minWidth: "46px", fontWeight: 600,
        color: candidate.weak ? COLORS.error : COLORS.accent } },
        Number(candidate.score || 0).toFixed(3)),
      candidate.weak && h("span", {
        style: { color: COLORS.error, fontSize: "10px", fontWeight: 700 },
      }, "WEAK"),
      h("span", { style: { minWidth: "124px", color: COLORS.muted } },
        candidate.result_index
          ? `${candidate.scraper} #${Number(candidate.result_index) + 1}`
          : candidate.scraper),
      h("span", { style: { flex: 1, minWidth: 0 } },
        h("div", null, title),
        h("div", { style: { ...S.muted, fontSize: "12px" } },
          [candidate.date, candidate.studio && candidate.studio.name, performers]
            .filter(Boolean).join(" · ")),
      ),
    );
  }

  function DuckSearchButton({ query }) {
    const raw = String(query || "").trim();
    if (!raw) return null;
    // Filenames are usually Studio_Title_Scene_720p.mp4.  Drop the media
    // extension, split on underscores and quote each part so DuckDuckGo
    // treats them as distinct phrases.
    const withoutExtension = raw.replace(
      /\.(?:mp4|mkv|avi|mov|wmv|m4v|webm|ts|flv|mpe?g)$/i, "");
    const parts = withoutExtension.split("_")
      .map((part) => part.trim()).filter(Boolean);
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

  function DiffTable({ rows, setRows }) {
    if (!rows.length) {
      return h("div", { style: S.muted }, "No changed fields in this result.");
    }
    return h("div", null,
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
      )),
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

    const candidate = preview && preview.candidates[selected];

    React.useEffect(() => {
      if (!candidate || !preview) {
        setRows([]);
        return;
      }
      setRows(fieldRows(preview.scene || {}, candidate, true));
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
      if (!fields.length && !markOrganized) {
        setError("Tick at least one field, or Mark scene organized, to apply.");
        return;
      }
      setApplying(true);
      setError("");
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
          organized: markOrganized,
        });
        setOpen(false);
        window.location.reload();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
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
        + "are kept.")) {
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
          setRows(fieldRows(data.scene, candidate || {}, true));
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
            preview && h("div", null,
              h("div", { style: { display: "grid", gridTemplateColumns: "minmax(280px, 390px) minmax(0,1fr)", gap: "18px" } },
                h("div", null,
                  h("div", { style: { ...S.muted, marginBottom: "8px" } },
                    `${preview.candidates.length} candidate(s); best ${preview.best_scraper || "—"}`),
                  preview.candidates.map((item, index) =>
                    h(CandidateButton, {
                      key: `${item.scraper}-${index}`,
                      candidate: item,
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
                        `${candidate.scraper} · ${candidate.seconds}s · ${candidate.tier}`),
                    ),
                    h("div", { style: { ...S.muted, marginBottom: "10px" } },
                      candidate.reason || ""),
                    candidate.weak && h("div", {
                      style: { color: COLORS.error, fontWeight: 600,
                        marginBottom: "10px" },
                    }, `Weak match — score ${Number(candidate.score || 0).toFixed(3)}`
                      + ` is below ${candidate.required_score || "the"} threshold.`
                      + " Verify before applying."),
                    h(DiffTable, { rows, setRows }),
                    h("div", { style: { display: "flex", justifyContent: "space-between", alignItems: "center", gap: "8px", marginTop: "16px", flexWrap: "wrap" } },
                      h("label", { style: { display: "flex", gap: "6px", alignItems: "center", ...S.muted } },
                        h("input", {
                          type: "checkbox", checked: markOrganized,
                          onChange: (e) => setMarkOrganized(e.target.checked),
                        }),
                        "Mark scene organized after apply"),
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
                        }, applying ? "Applying" : "Apply selected"),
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
    const [folder, setFolder] = React.useState("/data/media/Adult/2026");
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

    const refresh = async () => {
      try {
        const data = await runOperation({ mode: "scan_status" });
        setState(data || { status: "none", items: [] });
        setError("");
      } catch (exc) {
        setError(String(exc && exc.message || exc));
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
        setRows(fieldRows(preview.scene || {}, candidate, true));
      }).catch((exc) => {
        if (!cancelled) setError(String(exc && exc.message || exc));
      });
      return () => { cancelled = true; };
    }, [item && item.id]);

    const preview = current && current.preview;
    const candidate = preview && (preview.candidates || [])[selected];
    const externalUrl = candidate
      ? (candidate.source_url || (candidate.urls || [])[0] || preview.source_url)
      : preview && preview.source_url;

    const hasReviewChanges = Boolean(markOrganized)
      || coverChoice === "scraper"
      || deleteTags.length > 0
      || deletePerformers.length > 0
      || rows.some((row) => row.checked);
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
      const key = `${item.id}:${candidate.scraper}:`
        + `${candidate.result_index || 0}:${candidate.result_url || ""}`;
      if (imageCache.current[key]) {
        setCandidateImage(imageCache.current[key]);
        return;
      }
      let cancelled = false;
      const fetchViaBackend = () => {
        runOperation({
          mode: "candidate_image",
          scraper: candidate.scraper,
          title: preview.source_title,
          url: candidate.source_url || preview.source_url,
          result_index: candidate.result_index || 0,
          result_url: candidate.result_url || "",
          url_only: Boolean(preview && preview.url_only),
          generic: Boolean(candidate.generic),
        }).then((data) => {
          if (cancelled) return;
          const src = data && data.image;
          if (src) {
            imageCache.current[key] = src;
            setCandidateImage(src);
          }
        }).catch(() => {});
      };
      const direct = String(candidate.image || "");
      if (/^(https?:|data:)/i.test(direct)) {
        const image = new Image();
        image.onload = () => {
          if (cancelled) return;
          imageCache.current[key] = direct;
          setCandidateImage(direct);
        };
        image.onerror = () => {
          if (!cancelled) fetchViaBackend();
        };
        image.src = direct;
        return () => {
          cancelled = true;
          image.onload = null;
          image.onerror = null;
        };
      }
      fetchViaBackend();
      return () => { cancelled = true; };
    }, [item && item.id, candidate && candidate.scraper,
        candidate && candidate.image,
        candidate && candidate.source_url,
        preview && preview.source_url]);

    const choose = (nextIndex) => {
      setSelected(nextIndex);
      if (preview) {
        setRows(fieldRows(preview.scene || {},
          (preview.candidates || [])[nextIndex] || {},
          true));
      }
    };

    const start = async () => {
      setError("");
      setShowForm(false);
      try {
        await gql(
          `mutation($p: ID!, $t: String!, $a: Map) {
            runPluginTask(plugin_id: $p, task_name: $t, args_map: $a)
          }`,
          {
            p: PLUGIN_ID,
            t: "Scan scenes",
            a: {
              mode: "scan",
              scope,
              folder,
              limit: String(limit),
            },
          },
        );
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
      if (!fields.length && !markOrganized) {
        // Nothing to apply: treat the button as "Next".
        await mark("ignored");
        return;
      }
      setApplying(true);
      setError("");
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
          organized: markOrganized,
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
        + "are kept.")) {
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
            preview: { ...(prev.preview || {}), scene: data.scene },
          } : prev));
          setRows(fieldRows(data.scene, candidate || {}, true));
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
              h("label", null, "Folder contains",
                h("input", {
                  value: folder, onChange: (e) => setFolder(e.target.value),
                  style: { marginLeft: "10px", padding: "5px", minWidth: "360px" },
                })),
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
                        `${candidate.scraper} · ${candidate.seconds}s · ${candidate.tier}`)),
                    h("div", { style: { ...S.muted, marginBottom: "10px" } },
                      candidate.reason || ""),
                    h(DiffTable, { rows, setRows }),
                    nothingToChange && h("div", {
                      style: { ...S.muted, marginTop: "12px" },
                    }, "Nothing to review — everything already matches."),
                    h("div", { style: { display: "flex", justifyContent: "space-between", alignItems: "center", gap: "8px", marginTop: "16px", flexWrap: "wrap" } },
                      h("label", { style: { display: "flex", gap: "6px", alignItems: "center", ...S.muted } },
                        h("input", {
                          type: "checkbox", checked: markOrganized,
                          onChange: (e) => setMarkOrganized(e.target.checked),
                        }),
                        "Mark scene organized after apply"),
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
                        }, applying ? "Applying" : nothingToChange ? "Next" : "Apply selected & next")),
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
    const [folder, setFolder] = React.useState(savedForm.folder || "/data/media/Adult/2026");
    const [limit, setLimit] = React.useState(Number(savedForm.limit) || 50);
    const [deepScan, setDeepScan] = React.useState(Boolean(savedForm.deepScan));
    const [ignoreExistingMetadata, setIgnoreExistingMetadata] = React.useState(Boolean(savedForm.ignoreExistingMetadata));
    const [filenameOnly, setFilenameOnly] = React.useState(Boolean(savedForm.filenameOnly));
    const [stopping, setStopping] = React.useState(false);
    const [index, setIndex] = React.useState(0);
    const [current, setCurrent] = React.useState(null);
    const [selected, setSelected] = React.useState(0);
    const [rows, setRows] = React.useState([]);
    const [markOrganized, setMarkOrganized] = React.useState(false);
    const queueBootRef = React.useRef(false);
    const queueStartRef = React.useRef(0);
    const queueRetryTimer = React.useRef(null);
    const [deleteOpen, setDeleteOpen] = React.useState(false);
    const [deleteFile, setDeleteFile] = React.useState(false);
    const [deleteGenerated, setDeleteGenerated] = React.useState(false);
    const [deleting, setDeleting] = React.useState(false);
    const [deleteError, setDeleteError] = React.useState("");
    const [clearing, setClearing] = React.useState(false);
    const [copiedFilename, setCopiedFilename] = React.useState(false);
    const [goneToItems, setGoneToItems] = React.useState(() => {
      try {
        return JSON.parse(
          localStorage.getItem("scrape-orchestrator:gone-jobs") || "{}");
      } catch (_) {
        return {};
      }
    });
    const [view, setView] = React.useState(
      () => (window.location.hash === "#completed" ? "completed" : "review"));
    const [searchTitle, setSearchTitle] = React.useState("");
    const [searchUrl, setSearchUrl] = React.useState("");
    const [candidateImage, setCandidateImage] = React.useState("");
    const [coverChoice, setCoverChoice] = React.useState("current");
    const [excludedPerformers, setExcludedPerformers] = React.useState([]);
    const [excludedTags, setExcludedTags] = React.useState([]);
    const [excludeStudio, setExcludeStudio] = React.useState(false);
    const [deletePerformers, setDeletePerformers] = React.useState([]);
    const [deleteTags, setDeleteTags] = React.useState([]);
    const [deleteUrls, setDeleteUrls] = React.useState([]);
    const [extraPerformers, setExtraPerformers] = React.useState([]);
    const [extraTags, setExtraTags] = React.useState([]);
    const [extraUrls, setExtraUrls] = React.useState([]);
    const [manualStudio, setManualStudio] = React.useState("");
    const [manualValues, setManualValues] = React.useState({});
    const [openEditors, setOpenEditors] = React.useState({});
    const [extraPerformerInput, setExtraPerformerInput] = React.useState("");
    const [extraTagInput, setExtraTagInput] = React.useState("");
    const [extraUrlInput, setExtraUrlInput] = React.useState("");
    const [studioInput, setStudioInput] = React.useState("");
    const imageCache = React.useRef({});
    const pendingDeepenRef = React.useRef(null);
    const pendingDeepenActiveRef = React.useRef(false);

    React.useEffect(() => {
      try {
        localStorage.setItem("scrape-orchestrator:form", JSON.stringify({
          scope, folder, limit, deepScan, ignoreExistingMetadata, filenameOnly,
        }));
      } catch (_) {
        // localStorage can be unavailable in private/sandboxed contexts.
      }
    }, [scope, folder, limit, deepScan, ignoreExistingMetadata, filenameOnly]);

    React.useEffect(() => {
      try {
        localStorage.setItem(
          "scrape-orchestrator:gone-jobs", JSON.stringify(goneToItems));
      } catch (_) {
        // localStorage can be unavailable in private/sandboxed contexts.
      }
    }, [goneToItems]);

    React.useEffect(() => {
      const onHash = () => setView(
        window.location.hash === "#completed" ? "completed" : "review");
      window.addEventListener("hashchange", onHash);
      return () => window.removeEventListener("hashchange", onHash);
    }, []);

    const switchView = (next) => {
      setView(next);
      try {
        window.location.hash = next === "completed" ? "completed" : "";
      } catch (_) {
        // A sandboxed iframe may block hash changes.
      }
    };

    const refreshInFlight = React.useRef(false);
    const refresh = async () => {
      if (refreshInFlight.current) return null;
      refreshInFlight.current = true;
      try {
        const data = await runOperation({ mode: "scan_status" });
        setState(data || { status: "none", items: [] });
        return data;
      } catch (exc) {
        setError(String(exc && exc.message || exc));
        return null;
      } finally {
        refreshInFlight.current = false;
      }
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
    const pending = (state && state.items) || [];
    const completedItems = pending.filter((entry) =>
      entry.status === "applied" || entry.status === "ignored");
    const appliedCount = completedItems.filter(
      (entry) => entry.status === "applied").length;
    const ignoredCount = completedItems.filter(
      (entry) => entry.status === "ignored").length;
    const [completedFilter, setCompletedFilter] = React.useState("all");
    const [completedQuery, setCompletedQuery] = React.useState("");
    const filteredCompleted = completedItems.filter((entry) => {
      if (completedFilter !== "all" && entry.status !== completedFilter) {
        return false;
      }
      const query = completedQuery.trim().toLowerCase();
      if (!query) return true;
      return (entry.file || entry.title || `scene ${entry.id}`)
        .toLowerCase().includes(query);
    });
    const visibleItems = pending.filter((entry) =>
      entry.status !== "applied" && entry.status !== "ignored"
      && !applyJobs.some((job) =>
        (job.type === "apply" || job.type === "deepen")
        && String(job.sceneId) === String(entry.id)
        && (job.status === "queued" || job.status === "applying")));
    const item = visibleItems[index] || null;
    const itemApplied = Boolean(item && item.status === "applied");
    const currentJob = item && applyJobs.find((job) =>
      job.type === "apply"
      && String(job.sceneId) === String(item.id)
      && (job.status === "queued" || job.status === "applying"));
    const currentDeepenJob = item && applyJobs.find((job) =>
      job.type === "deepen"
      && String(job.sceneId) === String(item.id)
      && (job.status === "queued" || job.status === "applying"));
    const currentSceneIdRef = React.useRef(null);
    currentSceneIdRef.current = item ? String(item.id) : null;
    const viewedIdRef = React.useRef(sceneIdFromHash());
    const goToIndex = (nextIndex) => {
      if (!visibleItems.length) return;
      const bounded = Math.max(0, Math.min(nextIndex, visibleItems.length - 1));
      const entry = visibleItems[bounded];
      viewedIdRef.current = entry ? String(entry.id) : null;
      setIndex(bounded);
      replaceSceneHash(entry ? entry.id : null);
    };
    const isActionedItem = (entry) => Boolean(entry)
      && (entry.status === "applied" || applyJobs.some((job) =>
        String(job.sceneId) === String(entry.id)
        && (job.status === "queued" || job.status === "applying")));
    let nextUnactionedIndex = null;
    for (let pos = index + 1; pos < visibleItems.length; pos += 1) {
      if (!isActionedItem(visibleItems[pos])) {
        nextUnactionedIndex = pos;
        break;
      }
    }
    const isLastItem = visibleItems.length > 0 && index >= visibleItems.length - 1;
    const scanBusy = Boolean(
      state && (state.status === "running" || state.status === "stopping"));

    const visibleItemsKey = visibleItems.map((entry) => entry.id).join(",");
    React.useEffect(() => {
      if (!visibleItems.length) {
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

    React.useEffect(() => {
      setCurrent(null);
      setRows([]);
      setSelected(0);
      setDeleteOpen(false);
      setDeleteError("");
      setSearchTitle("");
      setSearchUrl("");
      setExtraPerformers([]);
      setExtraTags([]);
      setExtraUrls([]);
      setManualStudio("");
      setManualValues({});
      setOpenEditors({});
      setExtraPerformerInput("");
      setExtraTagInput("");
      setExtraUrlInput("");
      setStudioInput("");
      if (!item) return;
      replaceSceneHash(item.id);
      let cancelled = false;
      runOperation({ mode: "review_get", scene_id: item.id }).then((data) => {
        if (cancelled) return;
        setCurrent(data);
        const preview = data.preview || {};
        const candidate = (preview.candidates || [])[0] || {};
        setRows(fieldRows(preview.scene || {}, candidate, true));
      }).catch((exc) => {
        if (!cancelled) setError(String(exc && exc.message || exc));
      });
      return () => { cancelled = true; };
    }, [item && item.id]);

    const preview = current && (current.preview
      || { scene: {}, candidates: [], source_url: null });
    const candidate = preview && (preview.candidates || [])[selected];
    const externalUrl = candidate
      ? (candidate.source_url || (candidate.urls || [])[0] || preview.source_url)
      : preview && preview.source_url;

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
          candidates[nextSelected] || {}, true));
      } catch (_) {
        // The item may have been replaced by another operation.
      }
    };

    const historyKindLabel = (kind) => ({
      scan: "Scan",
      dig: "Dig deeper",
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
            open: index === 0,
            style: {
              border: `1px solid ${COLORS.line}`, borderRadius: "8px",
              padding: "8px 10px", marginBottom: "6px",
              background: COLORS.panel,
            },
          },
            h("summary", { style: { cursor: "pointer", fontWeight: 600 } },
              `${entry.ts || ""} · ${historyKindLabel(entry.kind)}`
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
              entry.kind === "deep-url" && h("div", { style: S.muted },
                "Previous scraper results were replaced by this URL pass."),
              ((entry.scrapers || []).length > 0)
                ? h("div", { style: { marginTop: "6px" } },
                    (entry.scrapers || []).map((scraper) => h("div", {
                      key: scraper.scraper || scraper.name,
                      style: { marginTop: "3px", ...S.muted },
                    },
                      `${scraper.scraper || scraper.name}`
                        + (scraper.name && scraper.name !== scraper.scraper
                          ? ` (${scraper.name})` : "")
                        + (scraper.tier ? ` · ${scraper.tier}` : "")
                        + ` · ${scraper.results || 0} result(s)`
                        + (scraper.best_score
                          ? ` · best ${Number(scraper.best_score).toFixed(3)}`
                          : "")
                        + (scraper.error ? ` · ${scraper.error}` : ""))))
                : h("div", { style: { ...S.muted, marginTop: "6px" } },
                    "No per-scraper details recorded for this pass.")))));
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
      // Keep the review data set current even when the user has moved to a
      // different scene.  The active pane is only reloaded if it still shows
      // the scene whose dig just finished.
      const stillShowing = String(currentSceneIdRef.current) === String(sceneId);
      refresh();
      if (stillShowing) reloadReview(sceneId);
    }, [applyJobs.map((job) => `${job.key}:${job.status}`).join(",")]);

    const hasReviewChanges = Boolean(markOrganized)
      || coverChoice === "scraper"
      || coverChoice === "none"
      || deleteTags.length > 0
      || deletePerformers.length > 0
      || deleteUrls.length > 0
      || rows.some((row) => row.checked)
      || Object.keys(manualValues).length > 0
      || extraPerformers.length > 0
      || extraTags.length > 0
      || extraUrls.length > 0
      || Boolean(manualStudio.trim());
    const nothingToChange = Boolean(current) && !hasReviewChanges;

    React.useEffect(() => {
      setCandidateImage("");
      // A filename-only review replaces the old metadata, so default to the
      // new scraped thumbnail instead of the existing scene cover.
      setCoverChoice(preview && preview.filename_only && !preview.deepened
        ? "scraper" : "current");
      if (!item || !candidate || !preview) return;
      const key = `${item.id}:${candidate.scraper}:`
        + `${candidate.result_index || 0}:${candidate.result_url || ""}`;
      if (imageCache.current[key]) {
        setCandidateImage(imageCache.current[key]);
        return;
      }
      let cancelled = false;
      runOperation({
        mode: "candidate_image",
        scraper: candidate.scraper,
        title: preview.source_title,
        url: candidate.source_url || preview.source_url,
        result_index: candidate.result_index || 0,
        result_url: candidate.result_url || "",
        url_only: Boolean(preview && preview.url_only),
        generic: Boolean(candidate.generic),
      }).then((data) => {
        if (cancelled) return;
        const src = data && data.image;
        if (src) {
          imageCache.current[key] = src;
          setCandidateImage(src);
        }
      }).catch(() => {});
      return () => { cancelled = true; };
    }, [item && item.id, candidate && candidate.scraper,
        candidate && candidate.source_url,
        preview && preview.source_url]);

    const choose = (nextIndex) => {
      setSelected(nextIndex);
      if (preview) {
        setRows(fieldRows(preview.scene || {},
          (preview.candidates || [])[nextIndex] || {},
          true));
      }
    };

    const proposedTagList = candidate
      ? (candidate.tag_matches || candidate.tags || []) : [];
    const proposedPerformerList = candidate
      ? (candidate.performers || []) : [];
    const clearTags = Boolean(
      (rows.find((row) => row.key === "tags") || {}).checked)
      && proposedTagList.length === 0 && extraTags.length === 0;
    const clearPerformers = Boolean(
      (rows.find((row) => row.key === "performers") || {}).checked)
      && proposedPerformerList.length === 0 && extraPerformers.length === 0;

    const addExtraValue = (value, setValue, list, setList) => {
      const text = String(value || "").trim();
      if (!text) return;
      if (!list.some((item) =>
        String(item).toLowerCase() === text.toLowerCase())) {
        setList([...list, text]);
      }
      setValue("");
    };

    const start = async () => {
      setError("");
      try {
        await gql(
          `mutation($p: ID!, $t: String!, $a: Map) {
            runPluginTask(plugin_id: $p, task_name: $t, args_map: $a)
          }`,
          {
            p: PLUGIN_ID,
            t: "Scan scenes",
            a: {
              mode: "scan", scope, folder, limit: String(limit),
              deep_scan: deepScan,
              ignore_existing_urls: ignoreExistingMetadata || filenameOnly,
              prefer_filename: ignoreExistingMetadata || filenameOnly,
              filename_only: filenameOnly,
            },
          },
        );
        await refresh();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      }
    };

    const resume = async () => {
      setError("");
      try {
        await gql(
          `mutation($p: ID!, $t: String!, $a: Map) {
            runPluginTask(plugin_id: $p, task_name: $t, args_map: $a)
          }`,
          {
            p: PLUGIN_ID,
            t: "Scan scenes",
            a: { mode: "scan", resume: 1 },
          },
        );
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

    const jumpToJob = (job) => {
      const pos = visibleItems.findIndex(
        (entry) => String(entry.id) === String(job.sceneId));
      if (pos >= 0) {
        goToIndex(pos);
        window.scrollTo({ top: 0, behavior: "smooth" });
        if (job.type === "deepen") {
          setGoneToItems((prev) => ({ ...prev, [job.key]: "item" }));
        }
      } else {
        if (job.type === "deepen") {
          setGoneToItems((prev) => ({ ...prev, [job.key]: "missing" }));
        }
        setError(`Scene ${job.sceneId} is no longer in the review list.`);
      }
    };

    const ignoreItem = async () => {
      if (!item) return;
      await mark("ignored");
    };

    const clearCompleted = async (statuses) => {
      try {
        await runOperation({ mode: "clear_completed", statuses });
        await refresh();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      }
    };

    const resetAll = async () => {
      if (!window.confirm(
        "Reset the entire review state?\n\n"
        + "This clears the current review list, all completed tasks, "
        + "the job queue, and applied/ignored history.\n\n"
        + "An in-flight apply will finish.")) {
        return;
      }
      setError("");
      try {
        await runOperation({ mode: "reset_all" });
        await refresh();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      }
    };

    const focusReviewItem = (sceneId, latest) => {
      const items = (latest && latest.items) || [];
      const reviewable = items.filter((entry) =>
        entry.status !== "applied" && entry.status !== "ignored");
      const pos = reviewable.findIndex(
        (entry) => String(entry.id) === String(sceneId));
      if (pos >= 0) {
        viewedIdRef.current = String(sceneId);
        setIndex(pos);
        replaceSceneHash(sceneId);
      }
    };

    const restoreCompleted = async (sceneId) => {
      try {
        await runOperation({
          mode: "review_mark", scene_id: sceneId, status: "pending",
        });
        focusReviewItem(sceneId, await refresh());
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      }
    };

    const undoApply = async (sceneId) => {
      try {
        await runOperation({ mode: "undo_apply", scene_id: sceneId });
        focusReviewItem(sceneId, await refresh());
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      }
    };

    const deleteCurrentScene = async () => {
      if (!item) return;
      setDeleting(true);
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
      } catch (exc) {
        setDeleteError(String(exc && exc.message || exc));
      } finally {
        setDeleting(false);
      }
    };

    const startQueue = (force = false) => {
      // Only one Process queue task is needed at a time.  While a job is
      // running, further enqueues are picked up by the running worker, so
      // starting another Stash task every few seconds just piles up
      // duplicate plugin processes.
      if (applyJobs.some((job) => job.status === "applying")) return;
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
      gql(
        `mutation($p: ID!, $t: String!, $a: Map) {
          runPluginTask(plugin_id: $p, task_name: $t, args_map: $a)
        }`,
        { p: PLUGIN_ID, t: "Process queue", a: { mode: "queue_process" } },
      ).catch(() => {});
    };

    const apply = async () => {
      if (!preview || !item || itemApplied) return;
      if (candidate && candidate.weak && !window.confirm(
        `Weak match: score ${Number(candidate.score || 0).toFixed(3)} is below `
        + `${candidate.required_score || "the"} threshold. Apply anyway?`)) {
        return;
      }
      const existingJob = applyJobs.find((job) =>
        job.type === "apply"
        && String(job.sceneId) === String(item.id)
        && (job.status === "queued" || job.status === "applying"));
      if (existingJob) return;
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
      if (manualStudio.trim() && !fields.includes("studio")) {
        fields.push("studio");
      }
      for (const key of Object.keys(manualValues)) {
        if (!fields.includes(key)) fields.push(key);
      }
      if (!fields.length && !markOrganized) {
        // Nothing to apply: move on (or back from the last entry).
        if (nextUnactionedIndex !== null) {
          goToIndex(nextUnactionedIndex);
        } else if (isLastItem) {
          goToIndex(index - 1);
        }
        return;
      }
      const target = item;
      const targetCandidate = candidate || {};
      const targetPreview = preview;
      const label = target.file || target.title || `scene ${target.id}`;
      try {
        await runOperation({
          mode: "queue_enqueue",
          job: {
            type: "apply",
            sceneId: String(target.id),
            label,
            scraper: targetCandidate.scraper || "",
            payload: {
              scene_id: String(target.id),
              scraper: targetCandidate.scraper || "",
              title: targetPreview.source_title,
              url: targetCandidate.source_url || targetPreview.source_url,
              result_index: targetCandidate.result_index || 0,
              result_url: targetCandidate.result_url || "",
              url_only: Boolean(targetPreview && targetPreview.url_only),
              generic: Boolean(targetCandidate.generic),
              fields,
              organized: markOrganized,
              excluded_performers: excludedPerformers,
              excluded_tags: excludedTags,
              exclude_studio: excludeStudio,
              ignore_existing_urls: Boolean(
                preview && preview.ignore_existing_urls),
              filename_only: Boolean(
                preview && preview.filename_only && !preview.deepened),
              add_tags: Boolean((rows.find((row) => row.key === "tags") || {}).checked),
              add_performers: Boolean(
                (rows.find((row) => row.key === "performers") || {}).checked),
              delete_tags: deleteTags.map((tag) => tag.id).filter(Boolean),
              delete_performers: deletePerformers
                .map((person) => person.id).filter(Boolean),
              delete_urls: deleteUrls,
              extra_performers: extraPerformers,
              extra_tags: extraTags,
              extra_urls: extraUrls,
              manual_studio: manualStudio.trim(),
              manual_values: manualValues,
              clear_tags: clearTags,
              clear_performers: clearPerformers,
              clear_cover: coverChoice === "none",
            },
          },
        });
        startQueue();
        await refresh();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      }
    };

    const clearCurrentData = async () => {
      if (!item) return;
      if (!window.confirm(
        "Clear all metadata from this scene?\n\n"
        + "Title, code, details, director, date, studio, performers, tags, "
        + "movies, groups, galleries, cover, rating, Stash IDs and external "
        + "URLs are removed.\n\n"
        + "Jellyfin links, oshash/phash fingerprints and generated previews "
        + "are kept.")) {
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
            preview: { ...(prev.preview || {}), scene: data.scene },
          } : prev));
          setRows(fieldRows(data.scene, candidate || {}, true));
          setCoverChoice("current");
          setDeleteTags([]);
          setDeletePerformers([]);
          setDeleteUrls([]);
        }
        await refresh();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      } finally {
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
      try {
        await runOperation({
          mode: "queue_enqueue",
          job: {
            type: "deepen",
            sceneId: String(item.id),
            label: query
              ? `Deep search: ${query}`
              : url ? `Deep search URL: ${url}` : `Dig deeper: ${label}`,
            payload: {
              scene_id: String(item.id),
              ...(query ? { search_title: query } : {}),
              ...(url ? { search_url: url } : {}),
            },
          },
        });
        pendingDeepenRef.current = String(item.id);
        pendingDeepenActiveRef.current = false;
        await refresh();
        await reloadReview(item.id);
        startQueue();
      } catch (exc) {
        setError(String(exc && exc.message || exc));
      }
    };

    const digDeeper = () => queueDeepen("", "");

    const deepSearch = () => {
      const query = searchTitle.trim();
      const url = searchUrl.trim();
      if (!query && !url) return;
      queueDeepen(query, url);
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
    const dangerButton = {
      ...pageButton, borderColor: COLORS.error, color: COLORS.error,
    };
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
      if (row.key === "studio" && candidate && candidate.studio_match) {
        const current = (preview.scene || {}).studio || {};
        const match = candidate.studio_match;
        const label = match.matched_name || match.name;
        const same = (current.id && match.id &&
                      String(current.id) === String(match.id))
          || (current.name && keyOf(current.name) === keyOf(label));
        return same
          ? h("span", { style: { color: COLORS.ok } }, label)
          : h(Pill, {
              label,
              kind: match.banned ? "banned" : match.exists ? "match" : "create",
              detail: match.name,
              excluded: excludeStudio,
              onClick: () => setExcludeStudio((value) => !value),
            });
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
          if (onScene) matching.push(name);
          else newPeople.push(person);
        }
        return h("div", null,
          matching.length
            ? h("div", { style: { color: COLORS.ok } }, matching.join(", "))
            : h("div", { style: { ...S.muted } }, "—"),
          newPeople.length > 0 && h("div", {
            style: { display: "flex", flexWrap: "wrap", gap: "4px", marginTop: "4px" },
          },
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
              }))));
      }
      if (row.key === "tags" && candidate && (candidate.tag_matches || []).length) {
        const currentTags = (preview.scene || {}).tags || [];
        const currentIds = new Set(currentTags
          .map((tag) => tag && tag.id).filter(Boolean).map(String));
        const currentNames = new Set(currentTags
          .map((tag) => keyOf(tag && tag.name)).filter(Boolean));
        const matching = [];
        const newTags = [];
        for (const tag of candidate.tag_matches) {
          const name = tag.matched_name || tag.name;
          const onScene = (tag.id && currentIds.has(String(tag.id)))
            || currentNames.has(keyOf(name));
          if (onScene) matching.push(name);
          else newTags.push(tag);
        }
        return h("div", null,
          matching.length
            ? h("div", { style: { color: COLORS.ok } }, matching.join(", "))
            : h("div", { style: { ...S.muted } }, "—"),
          newTags.length > 0 && h("div", {
            style: { display: "flex", flexWrap: "wrap", gap: "4px", marginTop: "4px" },
          },
            newTags.map((tag) =>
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
                  const remaining = newTags.filter(
                    (entry) => !next.includes(entry.name));
                  setRows((currentRows) => currentRows.map((row) =>
                    row.key === "tags"
                      ? { ...row, checked: remaining.length > 0
                          || deleteTags.length > 0 }
                      : row));
                },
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

    const currentCell = (row) => {
      const keyOf = (value) => String(value || "")
        .toLowerCase().replace(/[^a-z0-9]+/g, "");
      if (row.key === "title") {
        const same = sameValue(
          (preview.scene || {}).title, (candidate || {}).title);
        return h("span", { style: same ? { color: COLORS.ok } : S.cell },
          row.current || "—");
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
      if (row.key === "studio" && candidate && candidate.studio_match) {
        const current = (preview.scene || {}).studio || {};
        const match = candidate.studio_match;
        const label = match.matched_name || match.name;
        const same = (current.id && match.id &&
                      String(current.id) === String(match.id))
          || (current.name && keyOf(current.name) === keyOf(label));
        return h("span", { style: same ? { color: COLORS.ok } : S.muted },
          row.current || "—");
      }
      if (row.key === "performers") {
        const currentPeople = (preview.scene || {}).performers || [];
        const proposed = (candidate || {}).performers || [];
        const ids = new Set(proposed.map((p) => p.id).filter(Boolean).map(String));
        const names = new Set(proposed.map((p) => keyOf(p.matched_name || p.name)).filter(Boolean));
        if (!currentPeople.length) return h("span", { style: { ...S.muted } }, "—");
        const matching = [];
        const currentOnly = [];
        for (const person of currentPeople) {
          const name = person.name || "";
          const shared = (person.id && ids.has(String(person.id)))
            || names.has(keyOf(name));
          if (shared) matching.push(name);
          else currentOnly.push(person);
        }
        return h("div", null,
          h("div", { style: matching.length ? { color: COLORS.ok } : S.muted },
            matching.length ? matching.join(", ") : "—"),
          currentOnly.length > 0 && h("div", {
            style: { display: "flex", flexWrap: "wrap", gap: "4px", marginTop: "4px" },
          },
            currentOnly.map((person, i) => {
              const name = person.name || "";
              const marked = isDeleteMarked(person, deletePerformers);
              return h(Pill, {
                key: person.id || name || i,
                label: name,
                kind: marked ? "delete" : "plain",
                detail: marked ? "Will be removed" : "On scene, not in scrape result",
                onClick: () => toggleDelete(person, deletePerformers, setDeletePerformers),
              });
            })));
      }
      if (row.key === "tags") {
        const currentTags = (preview.scene || {}).tags || [];
        const proposed = (candidate || {}).tag_matches
          || (candidate || {}).tags || [];
        const ids = new Set(proposed.map((t) => t.id).filter(Boolean).map(String));
        const names = new Set(proposed.map((t) => keyOf(t.matched_name || t.name)).filter(Boolean));
        if (!currentTags.length) return h("span", { style: { ...S.muted } }, "—");
        const matching = [];
        const currentOnly = [];
        for (const tag of currentTags) {
          const name = tag.name || "";
          const shared = (tag.id && ids.has(String(tag.id)))
            || names.has(keyOf(name));
          if (shared) matching.push(name);
          else currentOnly.push(tag);
        }
        return h("div", null,
          h("div", { style: matching.length ? { color: COLORS.ok } : S.muted },
            matching.length ? matching.join(", ") : "—"),
          currentOnly.length > 0 && h("div", {
            style: { display: "flex", flexWrap: "wrap", gap: "4px", marginTop: "4px" },
          },
            currentOnly.map((tag, i) => {
              const name = tag.name || "";
              const marked = isDeleteMarked(tag, deleteTags);
              return h(Pill, {
                key: tag.id || name || i,
                label: name,
                kind: marked ? "delete" : "plain",
                detail: marked ? "Will be removed" : "On scene, not in scrape result",
                onClick: () => toggleDelete(tag, deleteTags, setDeleteTags),
              });
            })));
      }
      return h("span", { style: { ...S.cell, ...S.muted } }, row.current || "—");
    };

    const MULTI_MANUAL_FIELDS = new Set(["performers", "tags", "urls"]);
    const SCALAR_EDITABLE_FIELDS = new Set([
      "title", "code", "date", "details", "studio",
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
        const values = manualListFor(row.key);
        if (!values.length) return null;
        return h("div", {
          style: { display: "flex", flexWrap: "wrap", gap: "4px",
            marginTop: "4px" },
        }, values.map((entry) => h(Pill, {
          key: `${row.key}:manual:${entry}`,
          label: entry, kind: "new",
          detail: "Manual addition; click to remove",
          onClick: () => {
            setManualListFor(row.key,
              values.filter((item) => item !== entry));
          },
        })));
      }
      if (row.key === "studio") {
        if (!manualStudio) return null;
        return h("div", { style: { marginTop: "4px" } },
          h(Pill, {
            label: manualStudio, kind: "new",
            detail: "Manual studio; click to remove",
            onClick: () => setManualStudio(""),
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
                  });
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
              }),
          }, "Add"));
      }
      if (row.key === "studio") {
        return h("div", {
          style: { display: "flex", gap: "6px", alignItems: "center",
            flexWrap: "wrap", marginTop: "6px" },
        },
          h("input", {
            type: "text", value: studioInput,
            placeholder: "Set studio by name…",
            onChange: (e) => setStudioInput(e.target.value),
            onKeyDown: (e) => {
              if (e.key === "Enter" && studioInput.trim()) {
                setManualStudio(studioInput.trim());
                setStudioInput("");
                markRowChecked("studio");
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
            onClick: () => {
              if (studioInput.trim()) {
                setManualStudio(studioInput.trim());
                setStudioInput("");
                markRowChecked("studio");
              }
            },
          }, "Set"));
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
    },
      h("span", null, row.label),
      MULTI_MANUAL_FIELDS.has(row.key) && h("button", {
        type: "button",
        title: `Add ${row.label.toLowerCase()}`,
        onClick: () => toggleEditor(row.key),
        style: {
          border: `1px solid ${COLORS.line}`, background: COLORS.panel,
          color: COLORS.text, borderRadius: "999px", width: "22px",
          height: "22px", lineHeight: "18px", cursor: "pointer",
          padding: 0, flex: "0 0 auto", fontSize: "15px",
        },
      }, openEditors[row.key] ? "−" : "+"),
      SCALAR_EDITABLE_FIELDS.has(row.key) && h("button", {
        type: "button",
        title: `Edit ${row.label.toLowerCase()}`,
        onClick: () => toggleEditor(row.key),
        style: {
          border: "none", background: "transparent", color: COLORS.muted,
          cursor: "pointer", padding: "0 2px", fontSize: "13px",
          lineHeight: 1, flex: "0 0 auto",
        },
      }, "✎"));
    const valuesCell = (row, side) => {
      const content = side === "proposed"
        ? (candidate ? proposedCell(row) : null)
        : currentCell(row);
      return h("div", { style: S.cell },
        content,
        manualDisplay(row),
        openEditors[row.key] && manualEditor(row));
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
          h("div", { style: S.muted }, "Prioritised scrapers with review before apply."),
          h("div", { style: { ...S.muted, fontSize: "12px", marginTop: "4px" } },
            state
              ? `Backend: ${state.status || "?"} · ${state.scanned || 0}/${state.total || 0} scanned · ${visibleItems.length} in review`
                + (completedItems.length ? ` · ${completedItems.length} completed` : "")
              : "Reading scan state…"),
          error && h("div", { style: { ...S.error, marginTop: "6px" } }, error)),
        h("button", {
          type: "button", style: dangerButton,
          onClick: resetAll,
        }, "Reset all")),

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
          onClick: () => switchView("review"),
        }, "Review"),
        h("button", {
          type: "button",
          style: {
            ...pageButton,
            borderColor: view === "completed" ? COLORS.accent : COLORS.line,
            color: view === "completed" ? COLORS.accent : COLORS.text,
          },
          onClick: () => switchView("completed"),
        }, `Completed history${completedItems.length
          ? ` (${completedItems.length})` : ""}`)),

      view !== "completed" && state && state.status !== "none" && h("section", { style: card },
        h("div", { style: { display: "flex", gap: "14px", alignItems: "center", flexWrap: "wrap", marginBottom: "8px" } },
          h("strong", null, `Scan: ${state.status}`),
          h("span", { style: S.muted }, `${state.scanned || 0} / ${state.total || 0} scanned`),
          Object.keys(counts).length > 0 && h("span", { style: S.muted },
            Object.entries(counts).map(([k, v]) => `${k}: ${v}`).join(" · ")),
          (state.status === "running" || state.status === "stopping")
            && h("button", {
              type: "button",
              style: { ...pageButton, marginLeft: "auto" },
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
              ? "STOPPING" : "Stop scan")),
        h("div", { style: { height: "8px", background: COLORS.line, borderRadius: "4px", overflow: "hidden" } },
          h("div", { style: { height: "100%", width: `${progress * 100}%`, background: COLORS.accent } }))),

      view !== "completed" && h("section", { style: card },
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
              ? h("span", {
                  role: "button",
                  tabIndex: 0,
                  title: "Copy filename to clipboard",
                  onClick: () => copyFilename(
                    item.file || item.title || `scene ${item.id}`),
                  onKeyDown: (e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      copyFilename(
                        item.file || item.title || `scene ${item.id}`);
                    }
                  },
                  style: {
                    cursor: "pointer", overflowWrap: "anywhere",
                    textDecoration: "underline dotted", textUnderlineOffset: "3px",
                  },
                }, item.file || item.title || `scene ${item.id}`)
              : "Review Results",
            item && h(DuckSearchButton, {
              query: item.file || item.title || `scene ${item.id}`,
            }),
            copiedFilename && h("span", {
              style: { ...S.muted, fontSize: "11px", fontWeight: 400 },
            }, "Copied")),
          item && h("div", {
            style: { display: "flex", gap: "6px", alignItems: "center" },
          },
            h("button", {
              type: "button", style: pageButton,
              disabled: index <= 0,
              title: "First item",
              "aria-label": "First item",
              onClick: () => goToIndex(0),
            }, "First"),
            h("button", {
              type: "button",
              style: { ...pageButton, minWidth: "36px", textAlign: "center" },
              disabled: index <= 0,
              title: "Previous item",
              "aria-label": "Previous item",
              onClick: () => goToIndex(index - 1),
            }, "←"),
            h("span", { style: { ...S.muted, whiteSpace: "nowrap" } },
              `${index + 1} of ${visibleItems.length}`),
            h("button", {
              type: "button",
              style: { ...pageButton, minWidth: "36px", textAlign: "center" },
              disabled: nextUnactionedIndex === null,
              title: "Next unactioned item",
              "aria-label": "Next unactioned item",
              onClick: () => {
                if (nextUnactionedIndex !== null) {
                  goToIndex(nextUnactionedIndex);
                }
              },
            }, "→"),
            h("button", {
              type: "button", style: pageButton,
              disabled: visibleItems.length === 0 || index >= visibleItems.length - 1,
              title: "Last item",
              "aria-label": "Last item",
              onClick: () => goToIndex(visibleItems.length - 1),
            }, "Last"))),
        visibleItems.length === 0
          ? h("div", { style: S.muted },
              state && (state.status === "running"
                        || state.status === "stopping")
                ? "Scanning… results appear here as each scene finishes."
                : completedItems.length
                  ? "No items left to review."
                  : "No pending results. Set a folder below and start a scan.")
          : h("div", null,
              item && h("div", { style: { marginTop: "16px", paddingTop: "14px", borderTop: `1px solid ${COLORS.line}` } },
                current && preview
                  ? h("div", { style: { display: "grid", gridTemplateColumns: "minmax(280px,390px) minmax(0,1fr)", gap: "18px" } },
                      h("div", null,
                        candidate && h("div", {
                          style: { padding: "10px", marginBottom: "12px", borderRadius: "8px", border: `1px solid ${COLORS.line}`, background: COLORS.panel },
                        },
                          h("div", { style: { display: "flex", justifyContent: "space-between", gap: "8px", alignItems: "baseline" } },
                            h("span", { style: { color: COLORS.accent, fontWeight: 700 } }, Number(candidate.score || 0).toFixed(3)),
                            h("span", { style: S.muted }, candidate.scraper)),
                          candidate.title && h("div", {
                            style: { display: "flex", alignItems: "center",
                              gap: "8px", marginTop: "6px", flexWrap: "wrap" },
                          },
                            h("span", { style: { fontWeight: 600 } },
                              candidate.title),
                            h(DuckSearchButton, { query: candidate.title })),
                          h("div", { style: { ...S.muted, marginTop: "4px" } },
                            [candidate.date, candidate.studio && candidate.studio.name].filter(Boolean).join(" · ")),
                          candidate.details && h("div", { style: { marginTop: "6px", maxHeight: "110px", overflow: "auto" } }, candidate.details),
                          candidate.reason && h("div", { style: { ...S.muted, marginTop: "6px" } }, candidate.reason),
                          candidate.weak && h("div", {
                            style: { color: COLORS.error, fontWeight: 600,
                              marginTop: "6px" },
                          }, `Weak match — score ${Number(candidate.score || 0).toFixed(3)}`
                            + ` is below ${candidate.required_score || "the"} threshold.`
                            + " Verify before applying.")),
                        (preview.candidates || []).map((cand, i) =>
                          h(CandidateButton, {
                            key: `${cand.scraper}-${i}`,
                            candidate: cand,
                            active: i === selected,
                            onClick: () => choose(i),
                          })),
                        !candidate && h("div", {
                          style: {
                            padding: "10px", marginBottom: "12px",
                            borderRadius: "8px", border: `1px solid ${COLORS.line}`,
                            background: COLORS.panel,
                          },
                        },
                          h("div", { style: { ...S.muted, marginBottom: "8px" } },
                            "No scraper result"),
                          h(Thumb, {
                            src: `/scene/${item.id}/screenshot`,
                            label: "Current scene",
                            previewSrc: `/scene/${item.id}/preview`,
                          }),
                          h("div", { style: { marginTop: "4px", fontSize: "12px" } },
                            h("a", {
                              href: `/scenes/${item.id}`,
                              target: "_blank",
                              rel: "noopener",
                              style: { color: COLORS.accent },
                            }, "Open in Stash")),
                          h("div", { style: { ...S.muted, marginTop: "8px" } },
                            current.preview
                              ? "No scraper result for this scene."
                              : "No stored preview for this scene — run the scan again to retry."),
                        ),
                        h("div", { style: { marginTop: "12px" } },
                          h("button", {
                            type: "button", style: dangerButton,
                            disabled: Boolean(currentJob)
                              || Boolean(currentDeepenJob),
                            onClick: () => setDeleteOpen(true),
                          }, "Delete scene")),
                      ),
                      h("div", null,
                        h("div", null,
                          preview.filename_only && h("div", {
                            style: { ...S.muted, marginBottom: "8px" },
                          }, "Filename-only scan — existing metadata is ignored and will be replaced on apply."),
                          h("div", { style: { fontWeight: 700, marginBottom: "8px" } }, "Proposed changes"),
                          h("div", {
                            style: { ...fieldRow, gridTemplateColumns: candidate
                              ? "26px 110px minmax(0,1fr) minmax(0,1fr)"
                              : "26px 110px minmax(0,1fr)" },
                          },
                            h("span"), h("span", { style: { fontWeight: 600 } }, "Field"),
                            h("span", { style: S.muted }, "Current"),
                            candidate && h("span", null, "Proposed")),
                          candidate && h("div", { style: fieldRow },
                            h("input", {
                              type: "checkbox",
                              checked: coverChoice === "scraper",
                              onChange: (e) => setCoverChoice(e.target.checked ? "scraper" : "current"),
                            }),
                            h("span", { style: { fontWeight: 600 } }, "Cover"),
                            h("div", { style: S.cell },
                              h(Thumb, {
                                src: `/scene/${item.id}/screenshot`,
                                label: "Current scene",
                                previewSrc: `/scene/${item.id}/preview`,
                                selected: coverChoice === "current",
                                onClick: () => setCoverChoice("current"),
                              }),
                              h("div", { style: { marginTop: "4px", fontSize: "12px" } },
                                h("a", {
                                  href: `/scenes/${item.id}`,
                                  target: "_blank",
                                  rel: "noopener",
                                  style: { color: COLORS.accent },
                                }, "Open in Stash")),
                              ((preview.scene || {}).stash_ids || []).length > 0
                                && h("div", {
                                  style: { display: "flex", flexWrap: "wrap", gap: "4px", marginTop: "4px" },
                                },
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
                                  }))),
                            h("div", { style: S.cell },
                              h(Thumb, {
                                src: candidateImage,
                                label: `Scraper: ${candidate.scraper}`,
                                selected: coverChoice === "scraper",
                                onClick: () => setCoverChoice("scraper"),
                              }),
                              externalUrl && h("div", { style: { marginTop: "4px", fontSize: "12px" } },
                                h("a", {
                                  href: externalUrl,
                                  target: "_blank",
                                  rel: "noopener noreferrer",
                                  style: { color: COLORS.accent },
                                }, "Open external site")))),
                          rows.map((row, i) => h("div", {
                            key: row.key,
                            style: { ...fieldRow, gridTemplateColumns: candidate
                              ? "26px 110px minmax(0,1fr) minmax(0,1fr)"
                              : "26px 110px minmax(0,1fr)" },
                          },
                            h("input", {
                              type: "checkbox",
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
                            candidate && valuesCell(row, "proposed"))),
                          candidate && nothingToChange && h("div", {
                            style: { ...S.muted, marginTop: "12px" },
                          }, "Nothing to review — everything already matches."),
                          !candidate && !hasReviewChanges && h("div", {
                            style: { ...S.muted, marginTop: "12px" },
                          }, "No scraper result — use the + and edit controls, "
                            + "or Dig deeper or run a Deep search."),
                          h("div", {
                            style: { display: "flex", gap: "8px",
                              flexWrap: "wrap", alignItems: "center",
                              marginTop: "12px" },
                          },
                            h("input", {
                              type: "text", value: searchTitle,
                              placeholder: "New search title or name…",
                              onChange: (e) => setSearchTitle(e.target.value),
                              onKeyDown: (e) => {
                                if (e.key === "Enter") deepSearch();
                              },
                              style: {
                                padding: "7px 9px", borderRadius: "8px",
                                border: `1px solid ${COLORS.line}`,
                                background: COLORS.panel, color: COLORS.text,
                                font: "13px/1.2 system-ui, sans-serif",
                                minWidth: "240px",
                              },
                            }),
                            h("input", {
                              type: "text", value: searchUrl,
                              placeholder: "or paste a source URL…",
                              onChange: (e) => setSearchUrl(e.target.value),
                              onKeyDown: (e) => {
                                if (e.key === "Enter") deepSearch();
                              },
                              style: {
                                padding: "7px 9px", borderRadius: "8px",
                                border: `1px solid ${COLORS.line}`,
                                background: COLORS.panel, color: COLORS.text,
                                font: "13px/1.2 system-ui, sans-serif",
                                minWidth: "240px",
                              },
                            }),
                            h("button", {
                              type: "button", style: pageButton,
                              disabled: Boolean(currentDeepenJob) || !current
                                || (!searchTitle.trim() && !searchUrl.trim()),
                              onClick: deepSearch,
                            }, "Deep search")),
                          h("div", { style: { display: "flex", justifyContent: "space-between", alignItems: "center", gap: "8px", marginTop: "16px", flexWrap: "wrap" } },
                            h("label", { style: { display: "flex", gap: "6px", alignItems: "center", ...S.muted } },
                              h("input", {
                                type: "checkbox", checked: markOrganized,
                                onChange: (e) => setMarkOrganized(e.target.checked),
                              }),
                              "Mark scene organized after apply"),
                            h("div", { style: { display: "flex", gap: "8px", flexWrap: "wrap" } },
                              h("button", {
                                type: "button", style: dangerButton,
                                disabled: clearing || Boolean(currentJob)
                                  || Boolean(currentDeepenJob),
                                title: "Remove scene metadata but keep Jellyfin "
                                  + "links, fingerprints and generated previews",
                                onClick: clearCurrentData,
                              }, clearing ? "Clearing…" : "Clear current data"),
                              h("button", { type: "button", style: pageButton,
                                onClick: ignoreItem }, "Ignore"),
                              h("button", {
                                type: "button", style: pageButton,
                                disabled: Boolean(currentDeepenJob) || !current,
                                onClick: digDeeper,
                              }, currentDeepenJob
                                ? (currentDeepenJob.status === "applying"
                                    ? "Digging…" : "Dig queued")
                                : "Dig deeper"),
                              h("button", { type: "button", style:
                                currentJob || currentDeepenJob || itemApplied
                                  || !hasReviewChanges
                                  ? S.button : S.primary,
                                disabled: Boolean(currentJob)
                                  || Boolean(currentDeepenJob) || itemApplied
                                  || !hasReviewChanges,
                                onClick: apply },
                                currentJob
                                  ? (currentJob.status === "applying"
                                      ? "Applying" : "Queued")
                                  : currentDeepenJob
                                    ? (currentDeepenJob.status === "applying"
                                        ? "Digging…" : "Dig queued")
                                  : itemApplied ? "Already Applied"
                                  : !hasReviewChanges
                                    ? (isLastItem ? "Previous" : "Next")
                                  : !candidate ? "Apply manual values"
                                  : isLastItem
                                    ? "Apply & Previous"
                                    : "Apply selected & next"))))),
                        h("div", { style: { gridColumn: "1 / -1" } },
                          historyBlock))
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
      applyJobs.length > 0 && h("div", { style: { marginTop: "14px" } },
        h("div", {
          style: { display: "flex", alignItems: "center",
            justifyContent: "space-between", gap: "8px", marginBottom: "6px" },
        },
          h("div", { style: { fontWeight: 700 } }, "Background queue"),
          h("div", { style: { display: "flex", gap: "6px" } },
            h("button", {
              type: "button",
              style: { ...pageButton, padding: "3px 8px" },
              onClick: () => startQueue(true),
            }, "Process queue"),
            h("button", {
              type: "button",
              style: { ...pageButton, padding: "3px 8px" },
              onClick: async () => {
                try {
                  await runOperation({
                    mode: "queue_clear", statuses: ["done"],
                  });
                  await refresh();
                } catch (exc) {
                  setError(String(exc && exc.message || exc));
                }
              },
            }, "Clear finished"))),
        applyJobs.map((job) => h("div", {
          key: job.key,
          style: {
            display: "flex", alignItems: "baseline", gap: "8px",
            flexWrap: "wrap", padding: "6px 10px", marginBottom: "4px",
            borderRadius: "8px", border: `1px solid ${COLORS.line}`,
            borderLeft: `4px solid ${job.status === "error" ? COLORS.error
              : job.status === "done" ? COLORS.ok : COLORS.accent}`,
            background: COLORS.panel, fontSize: "12px",
          },
        },
          h("span", {
            style: {
              fontSize: "10px", fontWeight: 700, letterSpacing: ".04em",
              padding: "1px 6px", borderRadius: "999px",
              border: `1px solid ${job.type === "deepen"
                ? COLORS.warn : COLORS.accent}`,
              color: job.type === "deepen" ? COLORS.warn : COLORS.accent,
            },
          }, job.type === "deepen" ? "DIG" : "APPLY"),
          h("span", {
            title: job.label,
            style: {
              flex: "1 1 260px", minWidth: 0, overflow: "hidden",
              textOverflow: "ellipsis", whiteSpace: "nowrap",
            },
          }, job.label),
          h("span", {
            style: {
              fontWeight: 600,
              color: job.status === "error" ? COLORS.error
                : job.status === "done" ? COLORS.ok : COLORS.accent,
            },
          }, job.status === "queued" ? "Queued"
            : job.status === "applying"
              ? (job.type === "deepen" ? "Digging…" : "Applying…")
            : job.status === "done"
              ? (job.type === "deepen"
                  ? `Done (+${((job.changes && job.changes.added) || []).length})`
                  : "Applied")
            : "Failed"),
          (job.status === "error"
            || (job.type === "deepen" && job.status === "done")) && h("a", {
            href: "#",
            onClick: (e) => { e.preventDefault(); jumpToJob(job); },
            style: {
              color: job.status === "error" ? COLORS.error : COLORS.accent,
              textDecoration: "underline",
            },
          }, job.type === "deepen" && goneToItems[job.key]
            ? (goneToItems[job.key] === "missing" ? "Gone" : "Gone to Item")
            : "Go to item"),
          job.status === "error" && h("a", {
            href: "#",
            onClick: async (e) => {
              e.preventDefault();
              try {
                await runOperation({ mode: "queue_retry", key: job.key });
                startQueue();
                await refresh();
              } catch (exc) {
                setError(String(exc && exc.message || exc));
              }
            },
            style: { color: COLORS.accent, textDecoration: "underline" },
          }, "Retry"),
          job.status === "error" && h("div", {
            style: { flexBasis: "100%", color: COLORS.error },
          }, job.error)))),
      view === "completed" && h("section", { style: card },
        h("div", {
          style: {
            display: "flex", justifyContent: "space-between",
            alignItems: "center", gap: "8px", flexWrap: "wrap",
            marginBottom: "10px",
          },
        },
          h("div", { style: { fontWeight: 700 } },
            `Completed (${completedItems.length})`),
          h("div", {
            style: { display: "flex", gap: "6px", flexWrap: "wrap" },
          },
            h("button", {
              type: "button",
              style: { ...pageButton, padding: "3px 8px",
                borderColor: completedFilter === "all"
                  ? COLORS.accent : COLORS.line },
              onClick: () => setCompletedFilter("all"),
            }, `All (${completedItems.length})`),
            h("button", {
              type: "button",
              style: { ...pageButton, padding: "3px 8px",
                borderColor: completedFilter === "applied"
                  ? COLORS.accent : COLORS.line },
              onClick: () => setCompletedFilter("applied"),
            }, `Applied (${appliedCount})`),
            h("button", {
              type: "button",
              style: { ...pageButton, padding: "3px 8px",
                borderColor: completedFilter === "ignored"
                  ? COLORS.accent : COLORS.line },
              onClick: () => setCompletedFilter("ignored"),
            }, `Ignored (${ignoredCount})`),
            appliedCount > 0 && h("button", {
              type: "button", style: pageButton,
              onClick: () => clearCompleted(["applied"]),
            }, `Clear Applied (${appliedCount})`),
            ignoredCount > 0 && h("button", {
              type: "button", style: pageButton,
              onClick: () => clearCompleted(["ignored"]),
            }, `Clear Ignored (${ignoredCount})`))),
        h("input", {
          type: "text", value: completedQuery,
          placeholder: "Filter completed…",
          onChange: (e) => setCompletedQuery(e.target.value),
          style: {
            width: "100%", boxSizing: "border-box",
            padding: "7px 9px", marginBottom: "8px",
            borderRadius: "8px", border: `1px solid ${COLORS.line}`,
            background: COLORS.panel, color: COLORS.text,
            font: "13px/1.2 system-ui, sans-serif",
          },
        }),
        filteredCompleted.length === 0 && h("div", { style: S.muted },
          "No matching completed items."),
        filteredCompleted.map((entry) => h("div", {
          key: entry.id,
          style: {
            display: "flex", alignItems: "center", gap: "8px",
            flexWrap: "wrap", padding: "6px 0",
            borderBottom: `1px solid ${COLORS.line}`, fontSize: "12px",
          },
        },
          h("a", {
            href: `/scenes/${entry.id}`,
            target: "_blank",
            rel: "noopener",
            title: entry.file || entry.title || `scene ${entry.id}`,
            style: {
              flex: "1 1 260px", minWidth: 0, overflow: "hidden",
              textOverflow: "ellipsis", whiteSpace: "nowrap",
              color: COLORS.accent,
            },
          }, entry.file || entry.title || `scene ${entry.id}`),
          h("span", {
            style: {
              fontWeight: 600,
              color: entry.status === "applied" ? COLORS.ok : COLORS.muted,
            },
          }, entry.status === "applied" ? "Applied" : "Ignored"),
          entry.status === "applied" && h("button", {
            type: "button",
            style: { ...pageButton, padding: "3px 8px" },
            onClick: () => undoApply(entry.id),
          }, "Undo"),
          h("button", {
            type: "button",
            style: { ...pageButton, padding: "3px 8px" },
            onClick: () => restoreCompleted(entry.id),
          }, "Review again")))),
      view !== "completed" && h("section", { style: card },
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
          h("label", null, "Folder contains",
            h("input", {
              value: folder, onChange: (e) => setFolder(e.target.value),
              style: { display: "block", marginTop: "4px", padding: "6px", minWidth: "360px" },
            })),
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
  ensureToolbarEntry();
  ensureNavEntry();
  ensureSceneOperationMenu();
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