import type { LyricLine, ParsedSyncUri } from "./types";

export function esc(str: unknown): string {
  const d = document.createElement("div");
  d.textContent = str == null ? "" : String(str);
  return d.innerHTML;
}

export function fmtDur(sec: number): string {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

export function fmtSize(bytes: number): string {
  const n = Number(bytes) || 0;
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1).replace(".", ",")} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

export function normText(s: string | null | undefined): string {
  if (!s) return "";
  return s
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9 ]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function fingerprint(artist: string | null | undefined, title: string | null | undefined): string {
  return `${normText(artist)}::${normText(title)}`;
}

export function parseLrc(text: string | null | undefined): LyricLine[] {
  if (!text) return [];
  const lines: LyricLine[] = [];
  const re = /\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\](.*)/;
  for (const raw of text.split(/\r?\n/)) {
    const m = raw.match(re);
    if (!m) continue;
    const min = Number(m[1]);
    const sec = Number(m[2]);
    const msRaw = m[3] || "0";
    const frac = Number(msRaw) / Math.pow(10, msRaw.length);
    const txt = m[4].trim();
    if (txt) lines.push({ time: min * 60 + sec + frac, text: txt });
  }
  lines.sort((a, b) => a.time - b.time);
  return lines;
}

export function parseSyncUri(raw: string): ParsedSyncUri | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;

  try {
    if (trimmed.toLowerCase().startsWith("spotifree://")) {
      const u = new URL(trimmed.replace(/^spotifree:\/\//i, "https://spotifree.local/"));
      const urlParam = u.searchParams.get("url") || "";
      const tokenParam = u.searchParams.get("token") || "";
      const nameParam = u.searchParams.get("name") || undefined;
      if (!urlParam || !tokenParam) return null;
      return {
        url: urlParam.replace(/\/+$/, ""),
        token: tokenParam,
        name: nameParam,
      };
    }

    if (trimmed.startsWith("http://") || trimmed.startsWith("https://")) {
      const u = new URL(trimmed);
      const tokenParam = u.searchParams.get("token") || "";
      if (!tokenParam) return null;
      return {
        url: `${u.protocol}//${u.host}`,
        token: tokenParam,
        name: u.searchParams.get("name") || undefined,
      };
    }
  } catch {
    return null;
  }
  return null;
}

export function toast(msg: string, kind: "info" | "ok" | "err" = "info"): void {
  const stack = document.getElementById("toast-stack");
  if (!stack) return;
  const el = document.createElement("div");
  el.className = `toast ${kind === "ok" ? "is-ok" : kind === "err" ? "is-err" : ""}`;
  el.textContent = msg;
  stack.appendChild(el);
  setTimeout(() => {
    el.style.transition = "opacity 200ms ease, transform 200ms ease";
    el.style.opacity = "0";
    el.style.transform = "translateY(-6px)";
    setTimeout(() => el.remove(), 220);
  }, 3000);
}

export function confirmModal(title: string, body: string, okLabel = "Aceptar"): Promise<boolean> {
  return new Promise((resolve) => {
    const dlg = document.getElementById("confirm-dialog") as HTMLDialogElement | null;
    if (!dlg) {
      resolve(false);
      return;
    }
    const tEl = document.getElementById("confirm-title");
    const bEl = document.getElementById("confirm-body");
    const okBtn = document.getElementById("confirm-ok");
    const cancelBtn = document.getElementById("confirm-cancel");
    if (tEl) tEl.textContent = title;
    if (bEl) bEl.textContent = body;
    if (okBtn) okBtn.textContent = okLabel;

    const done = (val: boolean) => {
      dlg.close();
      okBtn?.removeEventListener("click", onOk);
      cancelBtn?.removeEventListener("click", onCancel);
      dlg.removeEventListener("cancel", onCancel);
      resolve(val);
    };
    const onOk = () => done(true);
    const onCancel = () => done(false);
    okBtn?.addEventListener("click", onOk);
    cancelBtn?.addEventListener("click", onCancel);
    dlg.addEventListener("cancel", onCancel);
    dlg.showModal();
  });
}

export function motionAllowed(reducedPref: boolean): boolean {
  if (reducedPref) return false;
  return !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

export function withViewTransition(fn: () => void, reducedPref: boolean): ViewTransition | null {
  const doc = document as Document & { startViewTransition?: (cb: () => void) => ViewTransition };
  if (typeof doc.startViewTransition === "function" && motionAllowed(reducedPref)) {
    return doc.startViewTransition(fn);
  }
  fn();
  return null;
}
