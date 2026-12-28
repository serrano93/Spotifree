import "./styles.css";
import { bridge } from "./bridge";
import type { LocalTrack } from "./types";
import { LibraryView } from "./ui/library";
import { PlayerUI } from "./ui/player";
import { ShareView, SyncView } from "./ui/sync";
import { toast, withViewTransition } from "./util";

type Tab = "library" | "sync" | "share";

const MOTION_KEY = "spotifree_reduced_motion";

declare global {
  interface Window {
    spotifreeBack?: () => boolean;
  }
}

let tracks: LocalTrack[] = [];
let activeTab: Tab = "library";
let reducedMotion = localStorage.getItem(MOTION_KEY) === "true";

function applyMotion(reduced: boolean): void {
  reducedMotion = reduced;
  localStorage.setItem(MOTION_KEY, String(reduced));
  document.documentElement.dataset.motion = reduced ? "reduced" : "full";
  const lbl = document.getElementById("motion-label");
  if (lbl) lbl.textContent = reduced ? "No" : "Sí";
}

function switchTab(next: Tab): void {
  if (next === activeTab) return;
  withViewTransition(() => {
    activeTab = next;
    document.querySelectorAll<HTMLElement>(".view").forEach((v) => {
      v.classList.toggle("is-active", v.dataset.view === next);
    });
    document.querySelectorAll<HTMLElement>(".nav-item[data-nav]").forEach((b) => {
      b.classList.toggle("is-active", b.dataset.nav === next);
    });
    const ws = document.getElementById("workspace");
    if (ws) ws.scrollTop = 0;
  }, reducedMotion);
}

async function reloadLibrary(): Promise<void> {
  tracks = await bridge.getLibrary();
  libraryView.refresh();
  shareView.refresh();
}

const playerUI = new PlayerUI({
  getTracks: () => tracks,
  isReducedMotion: () => reducedMotion,
  onShareTrack: (id, label) => {
    switchTab("share");
    shareView.sharePreset([id], label);
  },
});

const libraryView = new LibraryView(document.getElementById("view-library")!, {
  getTracks: () => tracks,
  isReducedMotion: () => reducedMotion,
  onPlayQueue: (list, startIndex, sourceEl) => playerUI.playQueue(list, startIndex, sourceEl),
  onShareTracks: (ids, label) => {
    switchTab("share");
    shareView.sharePreset(ids, label);
  },
  onDeleteTrack: async (id) => {
    await bridge.deleteTrack(id);
    await reloadLibrary();
    toast("Pista eliminada", "ok");
  },
  onGoSync: () => switchTab("sync"),
});

const syncView = new SyncView(document.getElementById("view-sync")!, {
  getTracks: () => tracks,
  onLibraryUpdated: reloadLibrary,
});

const shareView = new ShareView(document.getElementById("view-share")!, () => tracks);

window.spotifreeBack = (): boolean => {
  if (playerUI.isOpen()) {
    playerUI.closeSheet();
    return true;
  }
  if (activeTab === "library" && libraryView.hasActiveGroup()) {
    libraryView.exitGroup();
    return true;
  }
  if (activeTab !== "library") {
    switchTab("library");
    return true;
  }
  return false;
};

async function init(): Promise<void> {
  applyMotion(reducedMotion);

  document.getElementById("btn-motion")?.addEventListener("click", () => {
    applyMotion(!reducedMotion);
    toast(reducedMotion ? "Animaciones reducidas" : "Animaciones activadas");
  });

  document.querySelectorAll<HTMLButtonElement>(".nav-item[data-nav]").forEach((btn) => {
    btn.addEventListener("click", () => switchTab((btn.dataset.nav || "library") as Tab));
  });

  await reloadLibrary();
  playerUI.applyState(await bridge.getPlaybackState());
  shareView.onShareProgress(await bridge.getShareStatus());

  bridge.onPlaybackState((st) => playerUI.applyState(st));
  bridge.onSyncProgress((ev) => syncView.onSyncProgress(ev));
  bridge.onShareProgress((st) => shareView.onShareProgress(st));
}

init().catch((err) => toast(`Error al iniciar: ${(err as Error).message}`, "err"));
