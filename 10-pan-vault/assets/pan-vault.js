/* ==========================================================================
   10-pan-vault · 云盘研习台 (Baidu Netdisk Exam Study Studio)
   Zero-dependency offline ES6+ application engine (file:// & http:// safe)
   ========================================================================== */
(function () {
  'use strict';

  const STORAGE_KEY = 'exam_pan_vault';
  const IDB_NAME = 'exam_pan_vault_media';
  const IDB_STORE = 'media';

  // ---------- Utility Helpers ----------
  const $ = (id) => document.getElementById(id);
  const uid = (prefix) => `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;

  function escHtml(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function highlightMatch(text, query) {
    const raw = String(text == null ? '' : text);
    if (!query || !query.trim()) return escHtml(raw);
    const q = query.trim();
    const escapedQ = q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const re = new RegExp(`(${escapedQ})`, 'ig');
    const parts = raw.split(re);
    return parts
      .map((part, idx) => (idx % 2 === 1 ? `<mark>${escHtml(part)}</mark>` : escHtml(part)))
      .join('');
  }

  function toast(msg, duration = 2200) {
    const el = $('toast');
    if (!el) return;
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.remove('show'), duration);
  }

  async function copyText(text, successMsg) {
    const val = String(text || '');
    let ok = false;
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(val);
        ok = true;
      } catch (_) {}
    }
    if (!ok) {
      const ta = document.createElement('textarea');
      ta.value = val;
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      try {
        ok = document.execCommand('copy');
      } catch (_) {}
      document.body.removeChild(ta);
    }
    if (successMsg) toast(successMsg);
    return ok;
  }

  function formatDuration(sec) {
    const s = Math.max(0, Math.floor(sec || 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    if (h > 0) {
      return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`;
    }
    return `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`;
  }

  function parseTags(str) {
    return String(str || '')
      .split(/[\s,，;；、]+/)
      .map((s) => s.trim())
      .filter(Boolean);
  }

  // ---------- IndexedDB High-Capacity Media Vault ----------
  const mediaCache = new Map(); // mediaId -> dataUrl

  const MediaDB = {
    _dbPromise: null,
    open() {
      if (this._dbPromise) return this._dbPromise;
      this._dbPromise = new Promise((resolve) => {
        if (!window.indexedDB) {
          resolve(null);
          return;
        }
        try {
          const req = indexedDB.open(IDB_NAME, 1);
          req.onupgradeneeded = (e) => {
            const db = e.target.result;
            if (!db.objectStoreNames.contains(IDB_STORE)) {
              db.createObjectStore(IDB_STORE, { keyPath: 'id' });
            }
          };
          req.onsuccess = () => resolve(req.result);
          req.onerror = () => resolve(null);
        } catch (_) {
          resolve(null);
        }
      });
      return this._dbPromise;
    },
    async preloadAll() {
      const db = await this.open();
      if (!db) return;
      return new Promise((resolve) => {
        try {
          const tx = db.transaction(IDB_STORE, 'readonly');
          const store = tx.objectStore(IDB_STORE);
          const req = store.getAll();
          req.onsuccess = () => {
            (req.result || []).forEach((rec) => {
              if (rec && rec.id && rec.dataUrl) mediaCache.set(rec.id, rec.dataUrl);
            });
            resolve();
          };
          req.onerror = () => resolve();
        } catch (_) {
          resolve();
        }
      });
    },
    async put(id, dataUrl, name = '') {
      mediaCache.set(id, dataUrl);
      const db = await this.open();
      if (!db) return id;
      return new Promise((resolve) => {
        try {
          const tx = db.transaction(IDB_STORE, 'readwrite');
          tx.objectStore(IDB_STORE).put({ id, dataUrl, name, createdAt: Date.now() });
          tx.oncomplete = () => resolve(id);
          tx.onerror = () => resolve(id);
        } catch (_) {
          resolve(id);
        }
      });
    },
    async remove(id) {
      if (!id) return;
      mediaCache.delete(id);
      const db = await this.open();
      if (!db) return;
      return new Promise((resolve) => {
        try {
          const tx = db.transaction(IDB_STORE, 'readwrite');
          tx.objectStore(IDB_STORE).delete(id);
          tx.oncomplete = () => resolve();
          tx.onerror = () => resolve();
        } catch (_) {
          resolve();
        }
      });
    },
    async clearAll() {
      mediaCache.clear();
      const db = await this.open();
      if (!db) return;
      return new Promise((resolve) => {
        try {
          const tx = db.transaction(IDB_STORE, 'readwrite');
          tx.objectStore(IDB_STORE).clear();
          tx.oncomplete = () => resolve();
          tx.onerror = () => resolve();
        } catch (_) {
          resolve();
        }
      });
    },
    resolveSrc(assetSrc, mediaId) {
      if (assetSrc) return assetSrc;
      if (mediaId && mediaCache.has(mediaId)) return mediaCache.get(mediaId);
      return '';
    }
  };

  function fileToDataUrl(file, maxDim = 2200) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onerror = () => reject(new Error('read error'));
      reader.onload = () => {
        const rawUrl = reader.result;
        const img = new Image();
        img.onload = () => {
          if (img.width <= maxDim && img.height <= maxDim) {
            resolve(rawUrl);
            return;
          }
          const ratio = Math.min(maxDim / img.width, maxDim / img.height);
          const cw = Math.round(img.width * ratio);
          const ch = Math.round(img.height * ratio);
          const canvas = document.createElement('canvas');
          canvas.width = cw;
          canvas.height = ch;
          const ctx = canvas.getContext('2d');
          ctx.drawImage(img, 0, 0, cw, ch);
          resolve(canvas.toDataURL('image/jpeg', 0.9));
        };
        img.onerror = () => resolve(rawUrl);
        img.src = rawUrl;
      };
      reader.readAsDataURL(file);
    });
  }

  // ---------- Application State ----------
  let state = loadInitialState();

  const runtime = {
    activeMode: 'studio', // 'studio' | 'cloze' | 'quiz' | 'matrix'
    sideTypeFilter: 'all',
    sideStatusFilter: 'all',
    studioSubview: 'all', // 'all' | 'visual' | 'cloze' | 'quiz'
    mobilePane: 'center',
    // Companion local viewer
    companionUrl: '',
    companionName: '',
    companionKind: '', // 'pdf' | 'video' | 'audio' | 'image'
    companionTallPdf: false,
    companionIsAutoLocal: false,
    closedAutoCompanionMatId: '',
    mountScannedFiles: [],
    // Scratchpad live selection cache
    scratchSelText: '',
    // Mode 1 inline cloze reveal toggle
    matClozeAllRevealed: false,
    // Mode 2 Cloze Deck state
    clozeView: 'card', // 'card' | 'sheet'
    clozeIdx: 0,
    clozeCardRevealedMap: {}, // cardId -> Set of blank indices
    clozeSheetAllRevealed: false,
    autoMaskFallback: true,
    // Mode 3 Quiz state
    quizView: 'single', // 'single' | 'list'
    quizOnlyWrong: false,
    quizIdx: 0,
    quizSession: {}, // qId -> { selected: Set<string>, revealed: boolean, draft: string }
    // Modal editing contexts
    editingMaterialId: '',
    batchParsedDrafts: [],
    editingFolderId: '',
    editingClozeId: '',
    editingQuizId: '',
    quizModalStemAsset: '',
    quizModalStemMediaId: '',
    // Search palette
    searchHits: [],
    searchFocusIdx: 0,
    // Lightbox
    lbItems: [], // [{ src, caption }]
    lbIdx: 0,
    lbScale: 1,
    lbRot: 0,
    lbTx: 0,
    lbTy: 0,
    lbDragging: false,
    lbStartX: 0,
    lbStartY: 0
  };

  function createEmptyWorkspace() {
    return {
      version: 1,
      isSeedWorkspace: false,
      seedBannerDismissed: true,
      ui: {
        leftCollapsed: false,
        rightCollapsed: false,
        selectedFolderId: 'all',
        selectedMaterialId: '',
        recentMaterialIds: []
      },
      folders: [
        { id: 'fld_default_math', name: '公共课资料', parentId: '' },
        { id: 'fld_default_major', name: '专业课资料', parentId: '' },
        { id: 'fld_default_paper', name: '历年真题卷', parentId: '' }
      ],
      materials: [],
      clozeCards: [],
      questions: []
    };
  }

  function isLocalPythonServer() {
    if (!window.location.protocol.startsWith('http')) return false;
    const h = window.location.hostname || '';
    return h === '127.0.0.1' || h === 'localhost' || /^(192\.168\.|10\.|172\.(1[6-9]|2\d|3[01])\.)/.test(h);
  }

  function isAppleTouchDevice() {
    const ua = navigator.userAgent || '';
    return /iPad|iPhone|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  }

  function resolveDirectDocUrl(mat) {
    if (!mat) return '';
    if (mat.staticUrl) return mat.staticUrl;
    if (mat.localFilePath && isLocalPythonServer()) {
      return `/api/local-file?path=${encodeURIComponent(mat.localFilePath)}`;
    }
    return '';
  }

  function mergeBuiltinExamPacks(targetState) {
    const packs = [window.FJTZ_EXAM_PACK, window.FJTZ_INVEST_PACK, window.FJTZ_ZHAOAN_PV_PACK].filter(
      (p) => p && p.packId && Array.isArray(p.materials)
    );
    if (!packs.length) return false;
    targetState.importedPacks = Array.isArray(targetState.importedPacks) ? targetState.importedPacks : [];

    let changed = false;
    packs.forEach((pack) => {
      const staticMap = new Map(pack.materials.map((pm) => [pm.id, pm.staticUrl || '']));
      (targetState.materials || []).forEach((m) => {
        const sUrl = staticMap.get(m.id);
        if (sUrl && m.staticUrl !== sUrl) {
          m.staticUrl = sUrl;
          changed = true;
        }
      });

      if (targetState.importedPacks.includes(pack.packId)) return;

      if (pack.folder && !targetState.folders.some((f) => f.id === pack.folder.id)) {
        targetState.folders.unshift({ ...pack.folder });
      }
      const existingMatIds = new Set(targetState.materials.map((m) => m.id));
      pack.materials.forEach((m) => {
        if (!existingMatIds.has(m.id)) {
          targetState.materials.push({ ...m });
        }
      });
      const existingClozeIds = new Set(targetState.clozeCards.map((c) => c.id));
      (pack.clozeCards || []).forEach((c) => {
        if (!existingClozeIds.has(c.id)) {
          targetState.clozeCards.push({ ...c });
        }
      });
      const existingQIds = new Set(targetState.questions.map((q) => q.id));
      (pack.questions || []).forEach((q) => {
        if (!existingQIds.has(q.id)) {
          targetState.questions.push({ ...q });
        }
      });

      targetState.importedPacks.push(pack.packId);
      targetState.isSeedWorkspace = false;
      targetState.seedBannerDismissed = true;
      targetState.ui.selectedFolderId = pack.folder ? pack.folder.id : 'all';
      if (pack.materials[0]) {
        targetState.ui.selectedMaterialId = pack.materials[0].id;
      }
      targetState._savedAt = Date.now();
      changed = true;
    });

    return changed;
  }

  function loadInitialState() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && Array.isArray(parsed.materials)) {
          parsed.folders = Array.isArray(parsed.folders) ? parsed.folders : [];
          parsed.clozeCards = Array.isArray(parsed.clozeCards) ? parsed.clozeCards : [];
          parsed.questions = Array.isArray(parsed.questions) ? parsed.questions : [];
          parsed.ui = Object.assign(
            {
              leftCollapsed: false,
              rightCollapsed: false,
              selectedFolderId: 'all',
              selectedMaterialId: parsed.materials[0] ? parsed.materials[0].id : '',
              recentMaterialIds: []
            },
            parsed.ui || {}
          );
          if (mergeBuiltinExamPacks(parsed)) {
            try {
              localStorage.setItem(STORAGE_KEY, JSON.stringify(parsed));
            } catch (_) {}
          }
          return parsed;
        }
      }
    } catch (_) {}
    const base = createEmptyWorkspace();
    if (!mergeBuiltinExamPacks(base) && window.PAN_VAULT_SEED) {
      const seeded = window.PAN_VAULT_SEED();
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(seeded));
      } catch (_) {}
      return seeded;
    }
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(base));
    } catch (_) {}
    return base;
  }

  let diskSyncTimer = null;

  function snapshotReadingProgressToUi() {
    state.ui = state.ui || {};
    state.ui.activeMode = runtime.activeMode || 'studio';
    state.ui.clozeView = runtime.clozeView || 'card';
    state.ui.clozeIdx = runtime.clozeIdx || 0;
    state.ui.quizView = runtime.quizView || 'single';
    state.ui.quizIdx = runtime.quizIdx || 0;
    state.ui.quizOnlyWrong = !!runtime.quizOnlyWrong;
    if ($('clozeFolderFilter')) state.ui.clozeFolderFilter = $('clozeFolderFilter').value || 'all';
    if ($('clozeMaterialFilter')) state.ui.clozeMaterialFilter = $('clozeMaterialFilter').value || 'all';
    if ($('quizFolderFilter')) state.ui.quizFolderFilter = $('quizFolderFilter').value || 'all';
    if ($('quizMaterialFilter')) state.ui.quizMaterialFilter = $('quizMaterialFilter').value || 'all';
    if ($('quizTypeFilter')) state.ui.quizTypeFilter = $('quizTypeFilter').value || 'all';
  }

  function scheduleDiskSync() {
    if (!isLocalPythonServer()) return;
    clearTimeout(diskSyncTimer);
    diskSyncTimer = setTimeout(() => {
      fetch('/api/workspace-state', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(state)
      }).catch(() => {});
    }, 350);
  }

  function saveState() {
    snapshotReadingProgressToUi();
    state._savedAt = Date.now();
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    } catch (err) {
      toast('本地存储空间紧张，建议导出备份');
    }
    scheduleDiskSync();
    updateTopBadges();
  }

  // ---------- Baidu Netdisk Smart Parser & Auto-Pwd URL Builder ----------
  function inferResourceType(text) {
    const s = String(text || '').toLowerCase();
    // 1. Explicit file extensions always take strict precedence
    if (/\.(png|jpg|jpeg|webp|gif|bmp|svg)(?:\b|$|[?&#])/i.test(s)) return 'image';
    if (/\.(mp4|mkv|avi|mov|flv|webm|mp3|m4a|wav|flac)(?:\b|$|[?&#])/i.test(s)) return 'video';
    if (/\.pdf(?:\b|$|[?&#])/i.test(s)) return 'pdf';
    if (/\.(zip|rar|7z|tar|gz)(?:\b|$|[?&#])/i.test(s)) return 'folder';

    // 2. Fallback to Chinese title / subject keyword heuristics
    if (/导图|思维导图|图谱|记忆卡|公式卡|截屏|拍题/.test(s)) return 'image';
    if (/网课|视频|音频|强化班|基础班|冲刺班|全集|第\d+[讲集课]/.test(s)) return 'video';
    if (/讲义|真题|试卷|教材|辅导书|考案|解析卷|手册/.test(s)) return 'pdf';
    return 'folder';
  }

  function parseSingleShareBlock(block, idx) {
    const text = String(block || '').trim();
    if (!text) return null;

    const urlMatch = text.match(/https?:\/\/[^\s"'<>，。；！【】（）()]+/i);
    if (!urlMatch) return null;
    let shareUrl = urlMatch[0].replace(/[，。；！）),.;]+$/, '');

    // Extract pwd from URL ?pwd=XXXX first, then from surrounding text
    let pwd = '';
    const urlPwdMatch = shareUrl.match(/[?&]pwd=([A-Za-z0-9]{4})\b/i);
    if (urlPwdMatch) {
      pwd = urlPwdMatch[1];
    } else {
      const textPwdMatch = text.match(/(?:提取码|访问码|密码|pwd)\s*[:：=为是]?\s*([A-Za-z0-9]{4})\b/i);
      if (textPwdMatch) pwd = textPwdMatch[1];
    }

    // Clean title from remaining text
    let cleaned = text
      .replace(urlMatch[0], ' ')
      .replace(/通过(?:百度)?网盘分享的文件\s*[:：]?/gi, ' ')
      .replace(/我用百度网盘分享了\s*/gi, ' ')
      .replace(/(?:提取码|访问码|密码|pwd)\s*[:：=为是]?\s*[A-Za-z0-9]{4}\b/gi, ' ')
      .replace(/(?:链接|地址)\s*[:：]?/gi, ' ')
      .replace(/--来自百度网盘[^\n]*/gi, ' ')
      .replace(/复制这段内容后打开百度网盘[^\n]*/gi, ' ')
      .replace(/\s+/g, ' ')
      .trim();

    cleaned = cleaned.replace(/^[-—·•:：，「『【\s]+|[-—·•:：，」』】\s]+$/g, '').trim();
    const title = cleaned || `百度网盘备考资料 #${idx + 1}`;
    const resourceType = inferResourceType(title + ' ' + shareUrl);

    return {
      title,
      shareUrl,
      pwd,
      resourceType
    };
  }

  function parseBaiduShareText(rawText) {
    const raw = String(rawText || '').trim();
    if (!raw) return [];

    // Locate all URL occurrences to split multi-share blocks reliably
    const urlRe = /https?:\/\/[^\s"'<>，。；！【】（）()]+/gi;
    const matches = [...raw.matchAll(urlRe)];
    if (matches.length === 0) return [];
    if (matches.length === 1) {
      const one = parseSingleShareBlock(raw, 0);
      return one ? [one] : [];
    }

    // Split line-by-line or chunk-by-chunk around each URL
    const lines = raw.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    const urlLines = lines.filter((l) => /https?:\/\//i.test(l));

    // If each share is on its own line (e.g. `https://... 标题`), group non-url lines with adjacent url line
    const chunks = [];
    let buffer = [];
    for (let i = 0; i < lines.length; i++) {
      const ln = lines[i];
      const hasUrl = /https?:\/\//i.test(ln);
      if (hasUrl && buffer.some((b) => /https?:\/\//i.test(b))) {
        // Check if current line is NOT pwd line; start new chunk
        chunks.push(buffer.join(' '));
        buffer = [ln];
      } else {
        buffer.push(ln);
        // If next line starts a new "通过网盘分享" or another URL while we already have pwd
        if (
          i + 1 < lines.length &&
          buffer.some((b) => /https?:\/\//i.test(b)) &&
          (/通过(?:百度)?网盘分享/.test(lines[i + 1]) ||
            (/(?:提取码|pwd)/i.test(buffer.join(' ')) && /https?:\/\//i.test(lines[i + 1])))
        ) {
          chunks.push(buffer.join(' '));
          buffer = [];
        }
      }
    }
    if (buffer.length) chunks.push(buffer.join(' '));

    const results = [];
    chunks.forEach((ch) => {
      // Handle rare case where 2 URLs sit on the exact same line
      const subMatches = [...ch.matchAll(urlRe)];
      if (subMatches.length <= 1) {
        const parsed = parseSingleShareBlock(ch, results.length);
        if (parsed) results.push(parsed);
      } else {
        for (let k = 0; k < subMatches.length; k++) {
          const start = k === 0 ? 0 : subMatches[k].index;
          const end = k + 1 < subMatches.length ? subMatches[k + 1].index : ch.length;
          const sub = ch.slice(start, end);
          const parsed = parseSingleShareBlock(sub, results.length);
          if (parsed) results.push(parsed);
        }
      }
    });
    return results;
  }

  function buildPanAutoPwdUrl(shareUrl, pwd) {
    const raw = String(shareUrl || '').trim();
    if (!raw) return '';
    const cleanPwd = String(pwd || '').trim();
    if (!cleanPwd) return raw;
    if (/(?:pan|yun)\.baidu\.com/i.test(raw) && !/[?&]pwd=/i.test(raw)) {
      const hashIdx = raw.indexOf('#');
      const base = hashIdx >= 0 ? raw.slice(0, hashIdx) : raw;
      const hash = hashIdx >= 0 ? raw.slice(hashIdx) : '';
      const sep = base.includes('?') ? '&' : '?';
      return `${base}${sep}pwd=${encodeURIComponent(cleanPwd)}${hash}`;
    }
    return raw;
  }

  async function launchBaiduPan(mat) {
    if (!mat) return;
    const directDoc = resolveDirectDocUrl(mat);
    if (!mat.shareUrl && directDoc) {
      window.open(directDoc, '_blank', 'noopener,noreferrer');
      toast('已在新标签页全屏打开原卷文档');
      return;
    }
    if (!mat.shareUrl) {
      toast('该资料尚未填写百度网盘链接，请点击「编辑」补充');
      return;
    }
    const finalUrl = buildPanAutoPwdUrl(mat.shareUrl, mat.pwd);
    if (mat.pwd) {
      await copyText(mat.pwd);
      toast(`已复制提取码 [${mat.pwd}] 并打开百度网盘`);
    } else {
      toast('正在打开百度网盘链接…');
    }
    window.open(finalUrl, '_blank', 'noopener,noreferrer');
  }

  function stepProgressString(str, delta) {
    const raw = String(str || '').trim();
    if (!raw) return delta > 0 ? 'P.001' : 'P.001';
    // Match first number in progress marker (e.g. P.042 / 216 -> P.043 / 216, EP08 -> EP09)
    const m = raw.match(/(\d+)/);
    if (!m) return `${raw} ${delta > 0 ? '+1' : ''}`.trim();
    const origNumStr = m[1];
    const nextVal = Math.max(1, parseInt(origNumStr, 10) + delta);
    const padded =
      origNumStr.length > 1 && origNumStr.startsWith('0')
        ? String(nextVal).padStart(origNumStr.length, '0')
        : String(nextVal);
    return raw.slice(0, m.index) + padded + raw.slice(m.index + origNumStr.length);
  }

  // ---------- Folder & Material Lookup Helpers ----------
  function getFolderById(folderId) {
    return state.folders.find((f) => f.id === folderId) || null;
  }

  function getFolderPathName(folderId) {
    const fld = getFolderById(folderId);
    if (!fld) return '未分类';
    if (fld.parentId) {
      const parent = getFolderById(fld.parentId);
      if (parent) return `${parent.name} › ${fld.name}`;
    }
    return fld.name;
  }

  function getFolderAndDescendantIds(folderId) {
    const ids = new Set([folderId]);
    let added = true;
    while (added) {
      added = false;
      state.folders.forEach((f) => {
        if (f.parentId && ids.has(f.parentId) && !ids.has(f.id)) {
          ids.add(f.id);
          added = true;
        }
      });
    }
    return ids;
  }

  function getOrderedFolders() {
    const roots = state.folders.filter((f) => !f.parentId);
    const ordered = [];
    roots.forEach((r) => {
      ordered.push({ folder: r, depth: 0 });
      state.folders
        .filter((c) => c.parentId === r.id)
        .forEach((c) => ordered.push({ folder: c, depth: 1 }));
    });
    // Orphans fallback
    state.folders.forEach((f) => {
      if (!ordered.some((o) => o.folder.id === f.id)) {
        ordered.push({ folder: f, depth: 0 });
      }
    });
    return ordered;
  }

  function getMaterialById(matId) {
    return state.materials.find((m) => m.id === matId) || null;
  }

  function getFilteredSidebarMaterials() {
    const selFolder = state.ui.selectedFolderId || 'all';
    let list = state.materials.slice();

    if (selFolder === 'starred') {
      list = list.filter((m) => m.starred);
    } else if (selFolder === 'recent') {
      const recIds = state.ui.recentMaterialIds || [];
      list = recIds.map((id) => getMaterialById(id)).filter(Boolean);
    } else if (selFolder !== 'all') {
      const matchIds = getFolderAndDescendantIds(selFolder);
      list = list.filter((m) => matchIds.has(m.folderId));
    }

    if (runtime.sideTypeFilter !== 'all') {
      list = list.filter((m) => m.resourceType === runtime.sideTypeFilter);
    }
    if (runtime.sideStatusFilter !== 'all') {
      list = list.filter((m) => m.status === runtime.sideStatusFilter);
    }
    return list;
  }

  function selectMaterial(matId, switchToStudio = false) {
    const mat = getMaterialById(matId);
    if (!mat) return;
    state.ui.selectedMaterialId = mat.id;
    const rec = (state.ui.recentMaterialIds || []).filter((id) => id !== mat.id);
    rec.unshift(mat.id);
    state.ui.recentMaterialIds = rec.slice(0, 12);
    runtime.scratchSelText = '';
    saveState();

    if (switchToStudio && runtime.activeMode !== 'studio') {
      switchMode('studio');
    } else {
      renderStudio();
    }
  }

  function formatBadgeMeta(type) {
    switch (type) {
      case 'pdf':
        return { cls: 'fmt-pdf', label: 'PDF 讲义' };
      case 'video':
        return { cls: 'fmt-video', label: '音视频课' };
      case 'image':
        return { cls: 'fmt-image', label: '思维导图' };
      default:
        return { cls: 'fmt-folder', label: '资料合集' };
    }
  }

  function statusBadgeMeta(status) {
    switch (status) {
      case 'done':
        return { cls: 'st-done', label: '✓ 已学完' };
      case 'doing':
        return { cls: 'st-doing', label: '● 研习中' };
      default:
        return { cls: 'st-todo', label: '○ 待看' };
    }
  }

  // ---------- Header & Banner Rendering ----------
  function updateTopBadges() {
    $('navMatCount').textContent = state.materials.length;
    $('navClozeCount').textContent = state.clozeCards.length;
    $('navQuizCount').textContent = state.questions.length;
    const wrongCount = state.questions.filter((q) => q.isWrong).length;
    const wb = $('navWrongBadge');
    if (wrongCount > 0) {
      wb.textContent = `错${wrongCount}`;
      wb.classList.remove('hidden');
    } else {
      wb.classList.add('hidden');
    }

    const banner = $('seedBanner');
    if (state.isSeedWorkspace && !state.seedBannerDismissed) {
      banner.classList.remove('hidden');
    } else {
      banner.classList.add('hidden');
    }
  }

  function switchMode(mode) {
    runtime.activeMode = mode;
    document.querySelectorAll('.mode-btn').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.mode === mode);
    });
    ['studio', 'cloze', 'quiz', 'matrix'].forEach((m) => {
      const panel = $(`panel-${m}`);
      if (panel) panel.classList.toggle('hidden', m !== mode);
    });

    if (mode === 'studio') renderStudio();
    if (mode === 'cloze') {
      populateFilterSelects();
      renderClozeMode();
    }
    if (mode === 'quiz') {
      populateFilterSelects();
      renderQuizMode();
    }
    if (mode === 'matrix') {
      populateFilterSelects();
      renderMatrixMode();
    }
    saveState();
  }

  function populateFilterSelects() {
    const orderedFolders = getOrderedFolders();
    const folderOptionsHtml =
      `<option value="all">全部分类夹</option>` +
      orderedFolders
        .map(
          ({ folder, depth }) =>
            `<option value="${escHtml(folder.id)}">${depth ? '　↳ ' : '📂 '}${escHtml(folder.name)}</option>`
        )
        .join('');

    ['clozeFolderFilter', 'quizFolderFilter', 'matrixFolderFilter'].forEach((id) => {
      const sel = $(id);
      if (!sel) return;
      const prev = sel.value || 'all';
      sel.innerHTML = folderOptionsHtml;
      if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;
    });

    const matOptionsHtml =
      `<option value="all">全部百度网盘资料</option>` +
      state.materials
        .map((m) => `<option value="${escHtml(m.id)}">${escHtml(m.title)}</option>`)
        .join('');

    ['clozeMaterialFilter', 'quizMaterialFilter'].forEach((id) => {
      const sel = $(id);
      if (!sel) return;
      const prev = sel.value || 'all';
      sel.innerHTML = matOptionsHtml;
      if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;
    });
  }

  // ==========================================================================
  // MODE 1: Immersive 3-Column Reader Studio Rendering
  // ==========================================================================
  function applyStudioPaneCollapse() {
    const grid = $('studioGrid');
    grid.classList.toggle('left-collapsed', !!state.ui.leftCollapsed);
    grid.classList.toggle('right-collapsed', !!state.ui.rightCollapsed);
    grid.setAttribute('data-mobile-pane', runtime.mobilePane);

    $('expandLeftBtn').classList.toggle('hidden', !state.ui.leftCollapsed);
    $('expandRightBtn').classList.toggle('hidden', !state.ui.rightCollapsed);

    document.querySelectorAll('#mobilePaneBar button').forEach((b) => {
      b.classList.toggle('active', b.dataset.mpane === runtime.mobilePane);
    });
  }

  function renderFolderTree() {
    const tree = $('folderTree');
    const cur = state.ui.selectedFolderId || 'all';
    const starredCnt = state.materials.filter((m) => m.starred).length;
    const recentCnt = (state.ui.recentMaterialIds || []).filter((id) => getMaterialById(id)).length;

    let html = `
      <div class="folder-item ${cur === 'all' ? 'active' : ''}" data-fid="all">
        <span>📚 全部网盘资料</span>
        <span class="f-cnt">${state.materials.length}</span>
      </div>
      <div class="folder-item ${cur === 'starred' ? 'active' : ''}" data-fid="starred">
        <span>⭐ 星标重点资料</span>
        <span class="f-cnt">${starredCnt}</span>
      </div>
      <div class="folder-item ${cur === 'recent' ? 'active' : ''}" data-fid="recent">
        <span>🕒 最近研习足迹</span>
        <span class="f-cnt">${recentCnt}</span>
      </div>
      <div class="divider" style="margin:6px 0"></div>
    `;

    getOrderedFolders().forEach(({ folder, depth }) => {
      const descIds = getFolderAndDescendantIds(folder.id);
      const cnt = state.materials.filter((m) => descIds.has(m.folderId)).length;
      html += `
        <div class="folder-item ${depth ? 'is-child' : ''} ${cur === folder.id ? 'active' : ''}" data-fid="${escHtml(folder.id)}">
          <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
            ${depth ? '↳ 📁 ' : '📂 '}${escHtml(folder.name)}
          </span>
          <span class="row tight" style="flex-shrink:0">
            <span class="f-actions">
              <button type="button" class="pv-btn xs ghost" data-edit-folder="${escHtml(folder.id)}" title="重命名" style="padding:1px 4px">✎</button>
              <button type="button" class="pv-btn xs ghost" data-del-folder="${escHtml(folder.id)}" title="删除文件夹" style="padding:1px 4px">×</button>
            </span>
            <span class="f-cnt">${cnt}</span>
          </span>
        </div>
      `;
    });

    tree.innerHTML = html;
  }

  function renderSidebarMaterialList(filtered) {
    $('sideListHeading').textContent = `当前筛选资料 (${filtered.length})`;
    const box = $('sideMaterialList');

    if (filtered.length === 0) {
      box.innerHTML = `<div class="empty" style="padding:16px 8px;font-size:12px">暂无匹配资料</div>`;
    } else {
      box.innerHTML = filtered
        .map((m) => {
          const fmt = formatBadgeMeta(m.resourceType);
          const st = statusBadgeMeta(m.status);
          const isAct = m.id === state.ui.selectedMaterialId;
          return `
            <div class="mat-nav-card ${isAct ? 'active' : ''}" data-select-mat="${escHtml(m.id)}">
              <div class="row spread">
                <span class="fmt-badge ${fmt.cls}">${fmt.label}</span>
                <span style="font-size:11px;color:${m.status === 'done' ? 'var(--success)' : m.status === 'doing' ? 'var(--amber)' : 'var(--muted)'};font-weight:700">
                  ${m.starred ? '★ ' : ''}${st.label}
                </span>
              </div>
              <div class="mat-nav-title">${escHtml(m.title)}</div>
              <div class="mat-nav-meta">
                <span class="mono" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escHtml(m.progress || '未设进度')}</span>
                ${m.pwd ? `<span class="mono" style="color:var(--pan-blue);font-weight:700">码:${escHtml(m.pwd)}</span>` : ''}
              </div>
            </div>
          `;
        })
        .join('');
    }

    // Overall completion bar
    const total = state.materials.length;
    const doneCnt = state.materials.filter((m) => m.status === 'done').length;
    const pct = total ? Math.round((doneCnt / total) * 100) : 0;
    $('overallProgressLabel').textContent = `${doneCnt} / ${total} (${pct}%)`;
    $('overallProgressBar').style.width = `${pct}%`;
  }

  // ---------- Cloze Passage Renderer (Shared across Mode 1 & Mode 2) ----------
  function tokenizeClozeContent(content, useAutoMaskFallback) {
    const raw = String(content || '');
    const explicitRe = /\{\{([\s\S]+?)\}\}/g;
    if (explicitRe.test(raw)) {
      explicitRe.lastIndex = 0;
      const tokens = [];
      let lastIdx = 0;
      let blankIdx = 0;
      let m;
      while ((m = explicitRe.exec(raw)) !== null) {
        if (m.index > lastIdx) {
          tokens.push({ type: 'text', value: raw.slice(lastIdx, m.index) });
        }
        tokens.push({ type: 'blank', value: m[1], index: blankIdx++ });
        lastIdx = m.index + m[0].length;
      }
      if (lastIdx < raw.length) {
        tokens.push({ type: 'text', value: raw.slice(lastIdx) });
      }
      return tokens;
    }

    // Smart Auto-Mask Fallback when card has no {{...}} markers
    if (!useAutoMaskFallback) {
      return [{ type: 'text', value: raw }];
    }

    // Mask text right after Chinese/ASCII colons up to sentence break, or bold **...**
    const autoRe = /([：:]\s*)([^。\n；;！？!?]{3,42})/g;
    if (autoRe.test(raw)) {
      autoRe.lastIndex = 0;
      const tokens = [];
      let lastIdx = 0;
      let blankIdx = 0;
      let m;
      while ((m = autoRe.exec(raw)) !== null) {
        if (m.index > lastIdx) {
          tokens.push({ type: 'text', value: raw.slice(lastIdx, m.index) });
        }
        tokens.push({ type: 'text', value: m[1] });
        tokens.push({ type: 'blank', value: m[2].trim(), index: blankIdx++ });
        lastIdx = m.index + m[0].length;
      }
      if (lastIdx < raw.length) {
        tokens.push({ type: 'text', value: raw.slice(lastIdx) });
      }
      return tokens;
    }

    return [{ type: 'text', value: raw }];
  }

  function renderClozeHtml(card, revealedSet, allRevealed, useAutoMask) {
    const tokens = tokenizeClozeContent(card.content, useAutoMask);
    return tokens
      .map((tk) => {
        if (tk.type === 'text') return escHtml(tk.value);
        const isShown = allRevealed || (revealedSet && revealedSet.has(tk.index));
        const charLen = tk.value.length;
        if (isShown) {
          return `<span class="cloze-mask revealed-mask" data-card-id="${escHtml(card.id)}" data-blank-idx="${tk.index}" title="点击重新遮挡">${escHtml(tk.value)}</span>`;
        }
        return `<span class="cloze-mask hidden-mask" data-card-id="${escHtml(card.id)}" data-blank-idx="${tk.index}" title="点击揭晓此空">[ 点击揭晓 · ${charLen}字 ]</span>`;
      })
      .join('');
  }

  // ---------- Quiz Item Card Renderer (Shared across Mode 1 & Mode 3) ----------
  function getQuizSession(qId) {
    if (!runtime.quizSession[qId]) {
      runtime.quizSession[qId] = { selected: new Set(), revealed: false, draft: '' };
    }
    return runtime.quizSession[qId];
  }

  function renderQuestionCardHtml(q, opts = {}) {
    const sess = getQuizSession(q.id);
    const mat = getMaterialById(q.materialId);
    const typeLabel =
      q.type === 'multiple' ? '多选题' : q.type === 'subjective' ? '主观 / 看图大题' : '单选题';
    const typeBadgeCls =
      q.type === 'multiple' ? 'info' : q.type === 'subjective' ? 'warn' : 'teal';

    const stemImgSrc = MediaDB.resolveSrc(q.stemImgAsset, q.stemImgMediaId);
    const normAns = String(q.answer || '')
      .toUpperCase()
      .replace(/[^A-Z]/g, '');

    let bodyHtml = '';
    if (q.type === 'single' || q.type === 'multiple') {
      const optionsHtml = (q.options || [])
        .map((optStr, idx) => {
          const letterMatch = String(optStr).match(/^\s*([A-F])\s*[.、．:：)\）]\s*([\s\S]*)$/i);
          const letter = letterMatch ? letterMatch[1].toUpperCase() : String.fromCharCode(65 + idx);
          const text = letterMatch ? letterMatch[2] : optStr;
          const isSel = sess.selected.has(letter);
          let stateCls = isSel ? 'selected' : '';
          if (sess.revealed) {
            const isRightOpt = normAns.includes(letter);
            if (isRightOpt) stateCls = 'correct';
            else if (isSel && !isRightOpt) stateCls = 'wrong';
          }
          return `
            <button type="button" class="pv-option ${stateCls}" data-q-opt="${escHtml(q.id)}" data-opt-key="${letter}">
              <span class="opt-k">${letter}</span>
              <span style="flex:1">${escHtml(text)}</span>
            </button>
          `;
        })
        .join('');
      bodyHtml = `<div class="pv-options">${optionsHtml}</div>`;
    } else {
      bodyHtml = `
        <div class="mt-8">
          <label class="muted" style="font-size:12px;font-weight:650">✍️ 独立推演草稿区（先默写核心思路/公式，再展开标准解析核对）：</label>
          <textarea class="subjective-draft" data-q-draft="${escHtml(q.id)}" placeholder="在此输入你的解题切入点、辅助函数或关键公式…">${escHtml(sess.draft)}</textarea>
        </div>
      `;
    }

    let revealHtml = '';
    if (!sess.revealed) {
      revealHtml = `
        <button type="button" class="spoiler-shield" data-q-reveal="${escHtml(q.id)}">
          <span>👁️ 点击核对并展开答案与深度解析</span>
          ${opts.showEnterHint ? '<kbd>Enter</kbd>' : ''}
        </button>
      `;
    } else {
      const userChoiceStr = [...sess.selected].sort().join('');
      let verdictBadge = '';
      if (q.type !== 'subjective') {
        const isCorrect = userChoiceStr && userChoiceStr === normAns.split('').sort().join('');
        verdictBadge = userChoiceStr
          ? isCorrect
            ? `<span class="badge ok">✓ 回答正确（你的选择：${escHtml(userChoiceStr)}）</span>`
            : `<span class="badge bad">✕ 回答有误（你的选择：${escHtml(userChoiceStr)} · 已自动归入错题本）</span>`
          : `<span class="badge warn">直接查看解析（未作答）</span>`;
      }

      revealHtml = `
        <div class="answer-reveal-box">
          <div class="row spread mb-8">
            <div class="row tight">
              <strong style="color:var(--accent);font-size:14px">标准答案：<span class="mono">${escHtml(q.answer || '见解析')}</span></strong>
              ${verdictBadge}
            </div>
            <div class="row tight">
              ${
                q.type === 'subjective'
                  ? `
                <button type="button" class="pv-btn xs success" data-q-selfmark="${escHtml(q.id)}" data-mark="right">✅ 步骤全对</button>
                <button type="button" class="pv-btn xs danger" data-q-selfmark="${escHtml(q.id)}" data-mark="wrong">❌ 记入错题本</button>
              `
                  : ''
              }
              ${
                q.isWrong
                  ? `<button type="button" class="pv-btn xs amber" data-q-graduate="${escHtml(q.id)}">⚔️ 斩题移出错题本</button>`
                  : ''
              }
              <button type="button" class="pv-btn xs ghost" data-q-rehide="${escHtml(q.id)}">🙈 重新遮挡重做</button>
            </div>
          </div>
          <div style="font-size:13.5px;line-height:1.75;color:var(--ink-2);white-space:pre-wrap">${escHtml(q.explanation || '暂无详细解析')}</div>
        </div>
      `;
    }

    return `
      <article class="quiz-card" id="qcard_${escHtml(q.id)}">
        <div class="row spread">
          <div class="row tight">
            <span class="badge ${typeBadgeCls}">${typeLabel}</span>
            ${q.isWrong ? '<span class="badge bad">📕 错题本待斩</span>' : ''}
            ${
              opts.showSourceChip && mat
                ? `<button type="button" class="source-jump-chip" data-jump-mat="${escHtml(mat.id)}">🔗 溯源：${escHtml(mat.title.slice(0, 22))}${mat.title.length > 22 ? '…' : ''}${q.anchor ? ' · ' + escHtml(q.anchor) : ''}</button>`
                : q.anchor
                ? `<span class="tag mono">${escHtml(q.anchor)}</span>`
                : ''
            }
          </div>
          <div class="row tight">
            <button type="button" class="pv-btn xs ghost" data-edit-quiz="${escHtml(q.id)}">编辑</button>
            <button type="button" class="pv-btn xs ghost danger" data-del-quiz="${escHtml(q.id)}">删除</button>
          </div>
        </div>

        <div class="quiz-stem">${escHtml(q.stem)}</div>
        ${
          stemImgSrc
            ? `<img class="quiz-stem-img" src="${escHtml(stemImgSrc)}" alt="题目附图" data-zoom-single="${escHtml(stemImgSrc)}" data-zoom-caption="${escHtml(q.anchor || '题目附图')}" title="点击进入高清无极缩放视图" />`
            : ''
        }

        ${bodyHtml}
        ${revealHtml}
      </article>
    `;
  }

  // ---------- Render Center & Right Panes of Mode 1 ----------
  function renderStudio() {
    applyStudioPaneCollapse();
    renderFolderTree();

    // Update sidebar filter chips UI
    document.querySelectorAll('#typeFilterRow .mini-chip').forEach((c) => {
      c.classList.toggle('active', c.dataset.type === runtime.sideTypeFilter);
    });
    document.querySelectorAll('#statusFilterRow .mini-chip').forEach((c) => {
      c.classList.toggle('active', c.dataset.status === runtime.sideStatusFilter);
    });

    const filtered = getFilteredSidebarMaterials();
    renderSidebarMaterialList(filtered);

    // Ensure a valid active material is selected if available
    let activeMat = getMaterialById(state.ui.selectedMaterialId);
    if (!activeMat && filtered.length > 0) {
      activeMat = filtered[0];
      state.ui.selectedMaterialId = activeMat.id;
    }

    const emptyEl = $('studioEmptyState');
    const activeWrap = $('studioActiveContent');

    if (!activeMat) {
      emptyEl.classList.remove('hidden');
      activeWrap.classList.add('hidden');
      $('studioBreadcrumb').textContent = '暂无选中资料';
      $('scratchTextarea').value = '';
      $('scratchTextarea').disabled = true;
      $('scratchMatName').textContent = '未选择资料';
      $('scratchCharCount').textContent = '0 字';
      return;
    }

    emptyEl.classList.add('hidden');
    activeWrap.classList.remove('hidden');
    $('scratchTextarea').disabled = false;

    const folderPath = getFolderPathName(activeMat.folderId);
    $('studioBreadcrumb').textContent = `📂 ${folderPath}  ›  ${activeMat.title}`;

    // Hero Capsule
    const fmt = formatBadgeMeta(activeMat.resourceType);
    const fmtEl = $('mhFormatBadge');
    fmtEl.className = `fmt-badge ${fmt.cls}`;
    fmtEl.textContent = fmt.label;

    $('mhTitle').textContent = activeMat.title;
    const starBtn = $('mhStarBtn');
    starBtn.classList.toggle('starred', !!activeMat.starred);

    const openBtn = $('mhOpenPanBtn');
    const directDocUrl = resolveDirectDocUrl(activeMat);
    if (openBtn) {
      if (!activeMat.shareUrl && directDocUrl) {
        openBtn.innerHTML = '<span>📖 全屏打开原卷</span>';
        openBtn.title = '在独立标签页中全屏滑动阅读原卷（支持 iPad / 手机全屏缩放批注）';
      } else {
        openBtn.innerHTML = '<span>🚀 打开百度网盘 (自动带提取码)</span>';
        openBtn.title = '自动拼接 ?pwd= 提取码并复制提取码后打开百度网盘';
      }
    }

    syncAutoLocalCompanion(activeMat);

    const st = statusBadgeMeta(activeMat.status);
    const stBtn = $('mhStatusBtn');
    stBtn.className = `status-pill ${st.cls}`;
    stBtn.textContent = st.label;

    $('mhInnerPath').textContent = activeMat.innerPath || '（未备注网盘内子路径）';
    const pwdBadge = $('mhPwdBadge');
    if (activeMat.pwd) {
      pwdBadge.classList.remove('hidden');
      $('mhPwdText').textContent = activeMat.pwd;
    } else {
      pwdBadge.classList.add('hidden');
    }

    if (document.activeElement !== $('mhProgressInput')) {
      $('mhProgressInput').value = activeMat.progress || '';
    }

    $('mhTagRow').innerHTML =
      `<span class="tag">📁 ${escHtml(folderPath)}</span>` +
      (activeMat.tags || []).map((t) => `<span class="tag">#${escHtml(t)}</span>`).join('');

    // Subview visibility
    const gallery = activeMat.gallery || [];
    const matCards = state.clozeCards.filter((c) => c.materialId === activeMat.id);
    const matQuestions = state.questions.filter((q) => q.materialId === activeMat.id);

    $('subCntVisual').textContent = gallery.length + (runtime.companionUrl ? 1 : 0);
    $('subCntCloze').textContent = matCards.length;
    $('subCntQuiz').textContent = matQuestions.length;

    document.querySelectorAll('#stageSubtabGroup .subtab-btn').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.subview === runtime.studioSubview);
    });

    $('secVisual').classList.toggle(
      'hidden',
      runtime.studioSubview !== 'all' && runtime.studioSubview !== 'visual'
    );
    $('secCloze').classList.toggle(
      'hidden',
      runtime.studioSubview !== 'all' && runtime.studioSubview !== 'cloze'
    );
    $('secQuiz').classList.toggle(
      'hidden',
      runtime.studioSubview !== 'all' && runtime.studioSubview !== 'quiz'
    );

    // 1. Visual Gallery
    $('galleryCountBadge').textContent = `${gallery.length} 张快照`;
    const gGrid = $('galleryGrid');
    if (gallery.length === 0) {
      gGrid.innerHTML = `
        <div class="empty" style="grid-column:1/-1;padding:18px;border:1px dashed var(--line);border-radius:10px">
          暂无导图或板书截屏 · 看网课或读讲义时按 <kbd>Ctrl+V</kbd> 即可秒存高清截图！
        </div>
      `;
    } else {
      gGrid.innerHTML = gallery
        .map((g, idx) => {
          const src = MediaDB.resolveSrc(g.assetSrc, g.mediaId);
          return `
            <div class="gallery-card">
              <div class="gallery-thumb-wrap" data-open-lb="${idx}">
                ${src ? `<img src="${escHtml(src)}" alt="${escHtml(g.caption || '导图快照')}" loading="lazy" />` : '<div class="empty">图片加载中</div>'}
                <span class="gallery-zoom-pill">🔍 滚轮缩放漫游</span>
              </div>
              <div class="gallery-foot">
                <span class="gallery-caption" title="${escHtml(g.caption || '未命名快照')}">${escHtml(g.caption || '未命名快照')}</span>
                <span class="row tight" style="flex-shrink:0">
                  <button type="button" class="pv-btn xs ghost" data-rename-img="${escHtml(g.id)}" title="修改图注">✎</button>
                  <button type="button" class="pv-btn xs ghost danger" data-del-img="${escHtml(g.id)}" title="删除图片">×</button>
                </span>
              </div>
            </div>
          `;
        })
        .join('');
    }

    // 2. Material Cloze Cards
    $('matClozeBadge').textContent = matCards.length;
    const cList = $('matClozeList');
    if (matCards.length === 0) {
      cList.innerHTML = `<div class="empty">本资料暂未提炼考点挖空卡 · 可在右侧随手记划选文字点「✨ 转为考点挖空卡」</div>`;
    } else {
      cList.innerHTML = matCards
        .map((c) => {
          const revSet = runtime.clozeCardRevealedMap[c.id] || new Set();
          const mLabel = c.mastery === 2 ? '稳稳拿捏' : c.mastery === 1 ? '有点模糊' : '待背诵';
          const mCls = c.mastery === 2 ? 'ok' : c.mastery === 1 ? 'warn' : 'bad';
          return `
            <div class="list-item" id="ccard_${escHtml(c.id)}">
              <div class="row spread mb-8">
                <div class="row tight">
                  <strong style="font-size:14px">${escHtml(c.title)}</strong>
                  ${c.anchor ? `<span class="tag mono">${escHtml(c.anchor)}</span>` : ''}
                  <span class="badge ${mCls}">${mLabel}</span>
                </div>
                <div class="row tight">
                  <button type="button" class="pv-btn xs ghost" data-edit-cloze="${escHtml(c.id)}">编辑</button>
                  <button type="button" class="pv-btn xs ghost danger" data-del-cloze="${escHtml(c.id)}">删除</button>
                </div>
              </div>
              <div class="cloze-passage">${renderClozeHtml(c, revSet, runtime.matClozeAllRevealed, true)}</div>
            </div>
          `;
        })
        .join('');
    }

    // 3. Material Practice Questions
    $('matQuizBadge').textContent = matQuestions.length;
    const qList = $('matQuizList');
    if (matQuestions.length === 0) {
      qList.innerHTML = `<div class="empty">本资料暂无配套题目 · 点击右上角可单题录入（含截图大题）或批量粘贴导题</div>`;
    } else {
      qList.innerHTML = matQuestions.map((q) => renderQuestionCardHtml(q, { showSourceChip: false })).join('');
    }

    // 4. Right Pane Scratchpad
    const ta = $('scratchTextarea');
    if (document.activeElement !== ta) {
      ta.value = activeMat.notes || '';
    }
    $('scratchMatName').textContent = activeMat.title.slice(0, 18) + (activeMat.title.length > 18 ? '…' : '');
    $('scratchCharCount').textContent = `${(activeMat.notes || '').length} 字`;
  }

  // ---------- Zero-Upload Local Companion File Viewer ----------
  function inferCompanionKindFromPath(filePath) {
    const lower = String(filePath || '').toLowerCase().split(/[?#]/)[0];
    if (/\.(pdf|docx|html?|txt|md)$/.test(lower)) return 'pdf';
    if (/\.(mp4|mkv|webm|mov)$/.test(lower)) return 'video';
    if (/\.(mp3|m4a|wav|ogg|flac)$/.test(lower)) return 'audio';
    return 'image';
  }

  function syncAutoLocalCompanion(mat) {
    const baseDocUrl = resolveDirectDocUrl(mat);
    if (!mat || !baseDocUrl) {
      if (runtime.companionIsAutoLocal) {
        runtime.companionUrl = '';
        runtime.companionName = '';
        runtime.companionKind = '';
        runtime.companionIsAutoLocal = false;
        renderCompanionPlayer();
      }
      return;
    }
    if (runtime.closedAutoCompanionMatId === mat.id) {
      if (runtime.companionIsAutoLocal) {
        runtime.companionUrl = '';
        runtime.companionName = '';
        runtime.companionKind = '';
        runtime.companionIsAutoLocal = false;
      }
      renderCompanionPlayer();
      const intro = $('companionIntroBar');
      if (intro) {
        intro.innerHTML = `
          <div class="row spread" style="width:100%">
            <span style="font-size:12.5px;color:var(--ink-2)">📄 原卷已就绪：<code>${escHtml(mat.innerPath || mat.title)}</code></span>
            <button type="button" class="pv-btn xs primary" id="reopenAutoLocalBtn">📖 展开原卷内嵌阅读</button>
          </div>
        `;
        const reopenBtn = $('reopenAutoLocalBtn');
        if (reopenBtn) {
          reopenBtn.onclick = () => {
            runtime.closedAutoCompanionMatId = '';
            renderStudio();
          };
        }
      }
      return;
    }

    let expectedUrl = baseDocUrl;
    if (/\.pdf$/i.test(baseDocUrl) && mat.progress) {
      const pm = String(mat.progress).match(/P\.?\s*0*(\d+)/i);
      if (pm && parseInt(pm[1], 10) > 1) {
        expectedUrl += `#page=${parseInt(pm[1], 10)}`;
      }
    }
    if (runtime.companionUrl && runtime.companionUrl.split('#')[0] === expectedUrl.split('#')[0]) return;

    if (runtime.companionUrl && !runtime.companionIsAutoLocal) {
      URL.revokeObjectURL(runtime.companionUrl);
    }
    const nameRef = mat.localFilePath || mat.staticUrl || mat.title;
    const parts = String(nameRef).split(/[\\/]/);
    runtime.companionUrl = expectedUrl;
    runtime.companionName = parts[parts.length - 1] || mat.title;
    runtime.companionKind = inferCompanionKindFromPath(mat.staticUrl || mat.localFilePath);
    runtime.companionIsAutoLocal = true;
    renderCompanionPlayer();
  }

  function openLocalCompanionFile(file) {
    if (!file) return;
    if (runtime.companionUrl && !runtime.companionIsAutoLocal) {
      URL.revokeObjectURL(runtime.companionUrl);
    }
    runtime.companionIsAutoLocal = false;
    runtime.closedAutoCompanionMatId = '';
    const objUrl = URL.createObjectURL(file);
    runtime.companionUrl = objUrl;
    runtime.companionName = file.name;

    const nameLower = file.name.toLowerCase();
    if (file.type === 'application/pdf' || nameLower.endsWith('.pdf')) {
      runtime.companionKind = 'pdf';
    } else if (file.type.startsWith('video/') || /\.(mp4|mkv|webm|mov)$/.test(nameLower)) {
      runtime.companionKind = 'video';
    } else if (file.type.startsWith('audio/') || /\.(mp3|m4a|wav|ogg|flac)$/.test(nameLower)) {
      runtime.companionKind = 'audio';
    } else {
      runtime.companionKind = 'image';
    }

    renderCompanionPlayer();
    renderStudio();
    toast(`已开启本地同屏伴读：${file.name}`);
  }

  function closeLocalCompanion() {
    if (runtime.companionIsAutoLocal && state.ui.selectedMaterialId) {
      runtime.closedAutoCompanionMatId = state.ui.selectedMaterialId;
    } else if (runtime.companionUrl) {
      URL.revokeObjectURL(runtime.companionUrl);
    }
    runtime.companionUrl = '';
    runtime.companionName = '';
    runtime.companionKind = '';
    runtime.companionIsAutoLocal = false;
    $('companionPlayerWrap').classList.add('hidden');
    $('companionIntroBar').classList.remove('hidden');
    $('companionViewport').innerHTML = '';
    renderStudio();
  }

  function renderCompanionPlayer() {
    const wrap = $('companionPlayerWrap');
    const intro = $('companionIntroBar');
    const viewport = $('companionViewport');
    const ctrls = $('companionMediaControls');

    if (!runtime.companionUrl) {
      wrap.classList.add('hidden');
      intro.classList.remove('hidden');
      return;
    }

    intro.classList.add('hidden');
    wrap.classList.remove('hidden');
    $('companionFileName').textContent = runtime.companionName;

    if (runtime.companionKind === 'pdf') {
      const isActualPdf = /\.pdf($|#|\?)/i.test(runtime.companionUrl);
      ctrls.innerHTML = `
        <a class="pv-btn xs cobalt" href="${escHtml(runtime.companionUrl)}" target="_blank" rel="noopener" style="text-decoration:none">📖 全屏阅读原卷</a>
        <button type="button" class="pv-btn xs" id="togglePdfTallBtn">${runtime.companionTallPdf ? '恢复标准高度' : '↕ 加高沉浸阅读'}</button>
        <button type="button" class="pv-btn xs danger" id="closeCompanionBtn">✕ 收起</button>
      `;
      if (isActualPdf && isAppleTouchDevice()) {
        viewport.innerHTML = `
          <div style="padding:22px 18px;background:var(--surface-warm);text-align:center;border-top:1px solid var(--line)">
            <p style="margin:0 0 12px;font-size:13.5px;color:var(--ink-2)">
              📱 苹果 Safari 内嵌框仅预览 PDF 首页，点击下方按钮即可调起<strong>系统原生全屏多页阅读器</strong>（支持丝滑翻页与 Apple Pencil 批注）：
            </p>
            <a class="pv-btn cobalt" href="${escHtml(runtime.companionUrl)}" target="_blank" rel="noopener" style="text-decoration:none;padding:10px 20px;font-size:14px">
              📖 全屏打开整份 PDF 原卷（多页滑动）
            </a>
          </div>
        `;
      } else {
        viewport.innerHTML = `<iframe class="companion-pdf-frame ${runtime.companionTallPdf ? 'tall' : ''}" src="${escHtml(runtime.companionUrl)}" title="原卷伴读视窗"></iframe>`;
      }
    } else if (runtime.companionKind === 'video' || runtime.companionKind === 'audio') {
      const isVid = runtime.companionKind === 'video';
      ctrls.innerHTML = `
        <span style="opacity:0.8">倍速:</span>
        <button type="button" class="pv-btn xs" data-rate="1">1.0x</button>
        <button type="button" class="pv-btn xs" data-rate="1.25">1.25x</button>
        <button type="button" class="pv-btn xs amber" data-rate="1.5">1.5x</button>
        <button type="button" class="pv-btn xs" data-rate="2">2.0x</button>
        <button type="button" class="pv-btn xs primary" id="grabMediaTimeBtn">⏱ 抓时间戳入笔记</button>
        ${isVid ? '<button type="button" class="pv-btn xs" id="captureVideoFrameBtn">📸 截当前帧入画廊</button>' : ''}
        <button type="button" class="pv-btn xs danger" id="closeCompanionBtn">✕ 关闭</button>
      `;
      if (isVid) {
        viewport.innerHTML = `<video id="companionMediaEl" class="companion-video" src="${escHtml(runtime.companionUrl)}" controls playsinline></video>`;
      } else {
        viewport.innerHTML = `<div class="companion-audio-box"><audio id="companionMediaEl" src="${escHtml(runtime.companionUrl)}" controls style="width:100%"></audio></div>`;
      }
    } else {
      ctrls.innerHTML = `
        <button type="button" class="pv-btn xs" id="zoomCompanionImgBtn">🔍 全屏漫游查看</button>
        <button type="button" class="pv-btn xs danger" id="closeCompanionBtn">✕ 关闭伴读</button>
      `;
      viewport.innerHTML = `<div style="padding:12px;text-align:center;background:#18181b"><img src="${escHtml(runtime.companionUrl)}" alt="本地伴读图片" style="max-width:100%;max-height:480px;border-radius:6px" /></div>`;
    }
  }

  // ==========================================================================
  // MODE 2: Cloze & Active Recall Deck Rendering
  // ==========================================================================
  function getFilteredClozeCards() {
    const fId = $('clozeFolderFilter') ? $('clozeFolderFilter').value : 'all';
    const mId = $('clozeMaterialFilter') ? $('clozeMaterialFilter').value : 'all';
    const mas = $('clozeMasteryFilter') ? $('clozeMasteryFilter').value : 'all';

    let list = state.clozeCards.slice();
    if (fId && fId !== 'all') {
      const desc = getFolderAndDescendantIds(fId);
      list = list.filter((c) => {
        const mat = getMaterialById(c.materialId);
        const cf = c.folderId || (mat ? mat.folderId : '');
        return desc.has(cf);
      });
    }
    if (mId && mId !== 'all') {
      list = list.filter((c) => c.materialId === mId);
    }
    if (mas !== 'all') {
      list = list.filter((c) => String(c.mastery || 0) === mas);
    }
    return list;
  }

  function renderClozeMode() {
    document.querySelectorAll('#clozeViewToggle .subtab-btn').forEach((b) => {
      b.classList.toggle('active', b.dataset.cview === runtime.clozeView);
    });

    const total = state.clozeCards.length;
    const m0 = state.clozeCards.filter((c) => !c.mastery).length;
    const m1 = state.clozeCards.filter((c) => c.mastery === 1).length;
    const m2 = state.clozeCards.filter((c) => c.mastery === 2).length;
    $('clozeStatsGrid').innerHTML = `
      <div class="stat"><div class="k">总考点卡</div><div class="v">${total}</div></div>
      <div class="stat"><div class="k">待背诵 / 忘了</div><div class="v" style="color:var(--danger)">${m0}</div></div>
      <div class="stat"><div class="k">有点模糊</div><div class="v" style="color:var(--amber)">${m1}</div></div>
      <div class="stat"><div class="k">稳稳拿捏</div><div class="v" style="color:var(--success)">${m2}</div></div>
    `;

    const list = getFilteredClozeCards();
    const cardWrap = $('clozeFlashcardWrap');
    const sheetWrap = $('clozeSheetWrap');

    if (runtime.clozeView === 'card') {
      cardWrap.classList.remove('hidden');
      sheetWrap.classList.add('hidden');

      if (list.length === 0) {
        cardWrap.innerHTML = `<div class="stage-section"><div class="empty">当前筛选条件下暂无考点卡片</div></div>`;
        return;
      }
      if (runtime.clozeIdx >= list.length) runtime.clozeIdx = 0;
      if (runtime.clozeIdx < 0) runtime.clozeIdx = list.length - 1;
      if (state.ui && state.ui.clozeIdx !== runtime.clozeIdx) {
        state.ui.clozeIdx = runtime.clozeIdx;
        try { localStorage.setItem(STORAGE_KEY, JSON.stringify(state)); } catch (_) {}
        scheduleDiskSync();
      }

      const card = list[runtime.clozeIdx];
      const mat = getMaterialById(card.materialId);
      const revSet = runtime.clozeCardRevealedMap[card.id] || new Set();
      const tokens = tokenizeClozeContent(card.content, runtime.autoMaskFallback);
      const blankCount = tokens.filter((t) => t.type === 'blank').length;
      const allRev = blankCount > 0 && revSet.size >= blankCount;

      cardWrap.innerHTML = `
        <div class="flashcard-stage" id="activeFlashcardStage">
          <div>
            <div class="row spread mb-12">
              <div class="row tight">
                <span class="badge warn">第 ${runtime.clozeIdx + 1} / ${list.length} 张</span>
                <strong style="font-size:17px">${escHtml(card.title)}</strong>
              </div>
              <div class="row tight">
                ${
                  mat
                    ? `<button type="button" class="source-jump-chip" data-jump-mat="${escHtml(mat.id)}">🔗 溯源：${escHtml(mat.title.slice(0, 24))}${mat.title.length > 24 ? '…' : ''}${card.anchor ? ' · ' + escHtml(card.anchor) : ''}</button>`
                    : ''
                }
                <button type="button" class="pv-btn xs" data-edit-cloze="${escHtml(card.id)}">编辑卡片</button>
              </div>
            </div>
            <div class="divider"></div>
            <div class="cloze-passage lg" style="margin:20px 0">${renderClozeHtml(card, revSet, false, runtime.autoMaskFallback)}</div>
          </div>

          <div>
            <div class="divider"></div>
            <div class="row spread">
              <div class="row tight">
                <button type="button" class="pv-btn" id="fcPrevBtn">◀ 上一张</button>
                <button type="button" class="pv-btn amber" id="fcToggleAllBlanksBtn">
                  ${allRev ? '🙈 全部重新遮挡' : '👁️ 全部揭晓'} <kbd>Space</kbd>
                </button>
                <button type="button" class="pv-btn" id="fcNextBtn">下一张 ▶</button>
              </div>
              <div class="row tight">
                <span class="muted" style="font-size:12px">自评掌握度：</span>
                <button type="button" class="pv-btn danger ${!card.mastery ? 'active' : ''}" data-rate-cloze="${escHtml(card.id)}" data-rate="0">1 忘了 (重背)</button>
                <button type="button" class="pv-btn amber ${card.mastery === 1 ? 'active' : ''}" data-rate-cloze="${escHtml(card.id)}" data-rate="1">2 有点模糊</button>
                <button type="button" class="pv-btn success ${card.mastery === 2 ? 'active' : ''}" data-rate-cloze="${escHtml(card.id)}" data-rate="2">3 稳稳拿捏</button>
              </div>
            </div>
          </div>
        </div>
      `;
    } else {
      cardWrap.classList.add('hidden');
      sheetWrap.classList.remove('hidden');

      if (list.length === 0) {
        sheetWrap.innerHTML = `<div class="stage-section"><div class="empty">当前筛选条件下暂无考点卡片</div></div>`;
        return;
      }

      sheetWrap.innerHTML = `
        <div class="stage-section">
          <div class="section-head">
            <h3>📜 考前冲刺背诵单页（共 ${list.length} 条核心考点）</h3>
            <div class="row tight">
              <button type="button" class="pv-btn xs amber" id="sheetToggleAllBtn">
                ${runtime.clozeSheetAllRevealed ? '🙈 一键全部遮挡自测' : '👁️ 一键全部展开通读'}
              </button>
            </div>
          </div>
          <div class="list">
            ${list
              .map((c, i) => {
                const mat = getMaterialById(c.materialId);
                const revSet = runtime.clozeCardRevealedMap[c.id] || new Set();
                return `
                  <div class="list-item" id="sheet_clz_${escHtml(c.id)}">
                    <div class="row spread mb-8">
                      <div class="row tight">
                        <span class="badge teal">#${i + 1}</span>
                        <strong style="font-size:15px">${escHtml(c.title)}</strong>
                        ${
                          mat
                            ? `<button type="button" class="source-jump-chip" data-jump-mat="${escHtml(mat.id)}">🔗 ${escHtml(mat.title.slice(0, 18))}… ${c.anchor ? '· ' + escHtml(c.anchor) : ''}</button>`
                            : ''
                        }
                      </div>
                      <div class="row tight">
                        <button type="button" class="pv-btn xs ${!c.mastery ? 'danger' : ''}" data-rate-cloze="${escHtml(c.id)}" data-rate="0" data-stay="1">忘了</button>
                        <button type="button" class="pv-btn xs ${c.mastery === 1 ? 'amber' : ''}" data-rate-cloze="${escHtml(c.id)}" data-rate="1" data-stay="1">模糊</button>
                        <button type="button" class="pv-btn xs ${c.mastery === 2 ? 'success' : ''}" data-rate-cloze="${escHtml(c.id)}" data-rate="2" data-stay="1">拿捏</button>
                        <button type="button" class="pv-btn xs ghost" data-edit-cloze="${escHtml(c.id)}">✎</button>
                      </div>
                    </div>
                    <div class="cloze-passage">${renderClozeHtml(c, revSet, runtime.clozeSheetAllRevealed, runtime.autoMaskFallback)}</div>
                  </div>
                `;
              })
              .join('')}
          </div>
        </div>
      `;
    }
  }

  // ==========================================================================
  // MODE 3: Quiz & Spoiler-Protected Mode + Wrong Book
  // ==========================================================================
  function getFilteredQuestions() {
    const fId = $('quizFolderFilter') ? $('quizFolderFilter').value : 'all';
    const mId = $('quizMaterialFilter') ? $('quizMaterialFilter').value : 'all';
    const qType = $('quizTypeFilter') ? $('quizTypeFilter').value : 'all';

    let list = state.questions.slice();
    if (runtime.quizOnlyWrong) {
      list = list.filter((q) => q.isWrong);
    }
    if (fId && fId !== 'all') {
      const desc = getFolderAndDescendantIds(fId);
      list = list.filter((q) => {
        const mat = getMaterialById(q.materialId);
        const qf = q.folderId || (mat ? mat.folderId : '');
        return desc.has(qf);
      });
    }
    if (mId && mId !== 'all') {
      list = list.filter((q) => q.materialId === mId);
    }
    if (qType !== 'all') {
      list = list.filter((q) => q.type === qType);
    }
    return list;
  }

  function renderQuizMode() {
    document.querySelectorAll('#quizViewToggle .subtab-btn').forEach((b) => {
      b.classList.toggle('active', b.dataset.qview === runtime.quizView);
    });

    const wrongTotal = state.questions.filter((q) => q.isWrong).length;
    $('wrongBookBtnCnt').textContent = wrongTotal;
    const wbBtn = $('wrongBookToggleBtn');
    wbBtn.classList.toggle('danger', runtime.quizOnlyWrong);

    const attempted = state.questions.filter((q) => (q.attempts || 0) > 0).length;
    $('quizStatsGrid').innerHTML = `
      <div class="stat"><div class="k">题库总题量</div><div class="v">${state.questions.length}</div></div>
      <div class="stat"><div class="k">已作答演练</div><div class="v">${attempted}</div></div>
      <div class="stat"><div class="k">错题本待斩</div><div class="v" style="color:var(--danger)">${wrongTotal}</div></div>
      <div class="stat"><div class="k">主观/看图真题</div><div class="v" style="color:var(--amber)">${state.questions.filter((q) => q.type === 'subjective').length}</div></div>
    `;

    const list = getFilteredQuestions();
    const box = $('quizStageContainer');

    if (list.length === 0) {
      box.innerHTML = `
        <div class="stage-section">
          <div class="empty">
            ${runtime.quizOnlyWrong ? '🎉 太棒了！当前筛选下错题本已全部清空斩题！' : '当前筛选下暂无题目 · 可点击右上角录入单题或批量粘贴导题'}
          </div>
        </div>
      `;
      return;
    }

    if (runtime.quizView === 'single') {
      if (runtime.quizIdx >= list.length) runtime.quizIdx = 0;
      if (runtime.quizIdx < 0) runtime.quizIdx = list.length - 1;
      if (state.ui && state.ui.quizIdx !== runtime.quizIdx) {
        state.ui.quizIdx = runtime.quizIdx;
        try { localStorage.setItem(STORAGE_KEY, JSON.stringify(state)); } catch (_) {}
        scheduleDiskSync();
      }
      const q = list[runtime.quizIdx];

      box.innerHTML = `
        <div class="row spread mb-8">
          <span class="badge teal">当前进度：第 ${runtime.quizIdx + 1} / ${list.length} 题</span>
          <div class="row tight">
            <button type="button" class="pv-btn xs" id="quizPrevBtn">◀ 上一题</button>
            <button type="button" class="pv-btn xs primary" id="quizNextBtn">下一题 ▶</button>
          </div>
        </div>
        ${renderQuestionCardHtml(q, { showSourceChip: true, showEnterHint: true })}
      `;
    } else {
      box.innerHTML = list.map((q) => renderQuestionCardHtml(q, { showSourceChip: true })).join('');
    }
  }

  // ---------- Batch Question Text Parser ----------
  function parseBatchQuestionsText(rawText, materialId, defaultAnchor) {
    const text = String(rawText || '').trim();
    if (!text) return [];
    const mat = getMaterialById(materialId);
    const folderId = mat ? mat.folderId : '';

    // Split on numbered question starts like `1.` `2、` `【1】` at start of line
    const blocks = text
      .split(/(?:^|\n)\s*(?=(?:\d+\s*[.、．)\）]|【\d+】))/g)
      .map((b) => b.trim())
      .filter(Boolean);

    const parsed = [];
    blocks.forEach((blk) => {
      const cleanedBlk = blk.replace(/^(?:\d+\s*[.、．)\）]|【\d+】)\s*/, '');
      const ansMatch = cleanedBlk.match(/(?:^|\n)\s*(?:【?(?:标准|参考)?答案】?)\s*[:：]?\s*([^\n]+)/i);
      const expMatch = cleanedBlk.match(/(?:^|\n)\s*(?:【?(?:答案)?解析】?|【详解】)\s*[:：]?\s*([\s\S]+)$/i);

      let mainPart = cleanedBlk;
      if (ansMatch) mainPart = mainPart.slice(0, ansMatch.index);
      else if (expMatch) mainPart = mainPart.slice(0, expMatch.index);

      // Extract options A-F
      const optLines = [];
      const stemLines = [];
      mainPart.split(/\r?\n/).forEach((line) => {
        const trimmed = line.trim();
        if (/^[A-F]\s*[.、．:：)\）]/i.test(trimmed)) {
          optLines.push(trimmed);
        } else if (trimmed) {
          stemLines.push(trimmed);
        }
      });

      const stem = stemLines.join('\n').trim();
      if (!stem) return;

      let answer = ansMatch ? ansMatch[1].trim() : '';
      let explanation = '';
      if (expMatch) {
        explanation = expMatch[1].trim();
      } else if (ansMatch) {
        const tail = cleanedBlk.slice(ansMatch.index + ansMatch[0].length).trim();
        explanation = tail.replace(/^(?:【?解析】?)\s*[:：]?\s*/i, '').trim();
      }

      const letterOnly = answer.toUpperCase().replace(/[^A-F]/g, '');
      let type = 'single';
      if (optLines.length === 0) {
        type = 'subjective';
      } else if (letterOnly.length > 1) {
        type = 'multiple';
        answer = letterOnly;
      } else if (letterOnly.length === 1) {
        type = 'single';
        answer = letterOnly;
      }

      parsed.push({
        id: uid('q'),
        materialId: materialId || '',
        folderId,
        type,
        anchor: defaultAnchor || '',
        stem,
        stemImgAsset: '',
        stemImgMediaId: '',
        options: optLines,
        answer,
        explanation,
        isWrong: false,
        attempts: 0,
        lastChoice: '',
        updatedAt: Date.now()
      });
    });

    return parsed;
  }

  // ==========================================================================
  // MODE 4: Baidu Netdisk Matrix Rendering
  // ==========================================================================
  function getFilteredMatrixMaterials() {
    const q = ($('matrixFilterInput') ? $('matrixFilterInput').value : '').trim().toLowerCase();
    const fId = $('matrixFolderFilter') ? $('matrixFolderFilter').value : 'all';
    const st = $('matrixStatusFilter') ? $('matrixStatusFilter').value : 'all';

    let list = state.materials.slice();
    if (fId && fId !== 'all') {
      const desc = getFolderAndDescendantIds(fId);
      list = list.filter((m) => desc.has(m.folderId));
    }
    if (st !== 'all') {
      list = list.filter((m) => m.status === st);
    }
    if (q) {
      list = list.filter(
        (m) =>
          m.title.toLowerCase().includes(q) ||
          (m.pwd || '').toLowerCase().includes(q) ||
          (m.innerPath || '').toLowerCase().includes(q) ||
          (m.tags || []).some((t) => t.toLowerCase().includes(q))
      );
    }
    return list;
  }

  function renderMatrixMode() {
    const list = getFilteredMatrixMaterials();
    const tbody = $('matrixTableBody');

    if (list.length === 0) {
      tbody.innerHTML = `<tr><td colspan="7" class="matrix-empty-cell"><div class="empty">暂无符合筛选条件的百度网盘资料</div></td></tr>`;
      return;
    }

    tbody.innerHTML = list
      .map((m) => {
        const fmt = formatBadgeMeta(m.resourceType);
        const st = statusBadgeMeta(m.status);
        const cCnt = state.clozeCards.filter((c) => c.materialId === m.id).length;
        const qCnt = state.questions.filter((q) => q.materialId === m.id).length;
        const gCnt = (m.gallery || []).length;

        return `
          <tr>
            <td class="matrix-cell-title" data-label="资料名称" style="max-width:290px">
              <div class="row tight mb-8">
                <span class="fmt-badge ${fmt.cls}">${fmt.label}</span>
                ${m.starred ? '<span style="color:#d97706">★</span>' : ''}
              </div>
              <div style="font-weight:700;color:var(--ink);line-height:1.4">${escHtml(m.title)}</div>
            </td>
            <td data-label="所属分类" style="white-space:nowrap"><span class="tag">📁 ${escHtml(getFolderPathName(m.folderId))}</span></td>
            <td class="matrix-cell-path" data-label="路径与定位" style="max-width:260px">
              <div>
                <div class="mono" style="font-size:11.5px;color:var(--ink-2);word-break:break-all">${escHtml(m.innerPath || '/')}</div>
                <div class="mono muted" style="font-size:11.5px;margin-top:3px">定位：${escHtml(m.progress || '—')}</div>
              </div>
            </td>
            <td data-label="提取码" style="white-space:nowrap">
              ${
                m.pwd
                  ? `<span class="pwd-capsule" data-copy-pwd="${escHtml(m.pwd)}" title="点击复制提取码"><code>${escHtml(m.pwd)}</code> 📋</span>`
                  : '<span class="muted">免密/无</span>'
              }
            </td>
            <td data-label="沉淀资产" style="white-space:nowrap;font-size:12px">
              <div class="row tight">
                <span class="tag">图 ${gCnt}</span>
                <span class="tag">卡 ${cCnt}</span>
                <span class="tag">题 ${qCnt}</span>
              </div>
            </td>
            <td data-label="研习状态" style="white-space:nowrap">
              <button type="button" class="status-pill ${st.cls}" data-cycle-status="${escHtml(m.id)}">${st.label}</button>
            </td>
            <td class="matrix-cell-actions" data-label="快捷操作" style="text-align:right;white-space:nowrap">
              <div class="row tight" style="justify-content:flex-end">
                <button type="button" class="pv-btn xs cobalt" data-launch-pan="${escHtml(m.id)}">打开网盘</button>
                <button type="button" class="pv-btn xs primary" data-jump-mat="${escHtml(m.id)}">进入研习</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join('');
  }

  // ==========================================================================
  // Ctrl+K Global Cross-Layer Search
  // ==========================================================================
  function openGlobalSearch() {
    $('searchModal').classList.remove('hidden');
    const input = $('globalSearchInput');
    input.focus();
    input.select();
    runGlobalSearch(input.value);
  }

  function makeSnippet(fullText, query, radius = 34) {
    const s = String(fullText || '').replace(/\s+/g, ' ');
    if (!query) return s.slice(0, 72);
    const idx = s.toLowerCase().indexOf(query.toLowerCase());
    if (idx < 0) return s.slice(0, 72);
    const start = Math.max(0, idx - radius);
    const end = Math.min(s.length, idx + query.length + radius);
    return (start > 0 ? '…' : '') + s.slice(start, end) + (end < s.length ? '…' : '');
  }

  function runGlobalSearch(rawQuery) {
    const q = String(rawQuery || '').trim();
    const qLower = q.toLowerCase();
    const hits = [];

    // 1. Materials
    state.materials.forEach((m) => {
      const hay = `${m.title} ${m.innerPath || ''} ${m.pwd || ''} ${(m.tags || []).join(' ')} ${m.progress || ''}`.toLowerCase();
      if (!q || hay.includes(qLower)) {
        hits.push({
          group: '📁 网盘资料',
          titleHtml: highlightMatch(m.title, q),
          subHtml: `路径：${highlightMatch(m.innerPath || '/', q)} · 提取码：<code>${highlightMatch(m.pwd || '无', q)}</code>`,
          crumb: getFolderPathName(m.folderId),
          action: () => {
            closeModal('searchModal');
            runtime.mobilePane = 'center';
            selectMaterial(m.id, true);
            pulseElement('materialHeroCard');
          }
        });
      }
    });

    // 2. Scratchpad Notes
    if (q) {
      state.materials.forEach((m) => {
        if ((m.notes || '').toLowerCase().includes(qLower)) {
          hits.push({
            group: '📝 随手记笔记',
            titleHtml: `${escHtml(m.title)} 的研习笔记`,
            subHtml: highlightMatch(makeSnippet(m.notes, q), q),
            crumb: m.progress || '',
            action: () => {
              closeModal('searchModal');
              state.ui.rightCollapsed = false;
              runtime.mobilePane = 'right';
              selectMaterial(m.id, true);
              $('scratchTextarea').focus();
            }
          });
        }
      });
    }

    // 3. Cloze Cards
    state.clozeCards.forEach((c) => {
      const hay = `${c.title} ${c.content} ${c.anchor || ''} ${(c.tags || []).join(' ')}`.toLowerCase();
      if (!q ? hits.length < 14 : hay.includes(qLower)) {
        const mat = getMaterialById(c.materialId);
        hits.push({
          group: '🧠 考点卡片',
          titleHtml: highlightMatch(c.title, q),
          subHtml: highlightMatch(makeSnippet(c.content.replace(/\{\{|\}\}/g, ''), q), q),
          crumb: mat ? `${mat.title.slice(0, 16)}… ${c.anchor || ''}` : c.anchor || '',
          action: () => {
            closeModal('searchModal');
            switchMode('cloze');
            $('clozeFolderFilter').value = 'all';
            $('clozeMaterialFilter').value = 'all';
            $('clozeMasteryFilter').value = 'all';
            const allCards = getFilteredClozeCards();
            const idx = allCards.findIndex((item) => item.id === c.id);
            runtime.clozeView = 'card';
            runtime.clozeIdx = idx >= 0 ? idx : 0;
            renderClozeMode();
            pulseElement('activeFlashcardStage');
          }
        });
      }
    });

    // 4. Exam Questions
    state.questions.forEach((qu) => {
      const hay = `${qu.stem} ${(qu.options || []).join(' ')} ${qu.explanation || ''} ${qu.anchor || ''}`.toLowerCase();
      if (!q ? hits.length < 18 : hay.includes(qLower)) {
        const mat = getMaterialById(qu.materialId);
        hits.push({
          group: '🎯 题库与错题',
          titleHtml: highlightMatch(makeSnippet(qu.stem, q, 40), q),
          subHtml: `解析摘要：${highlightMatch(makeSnippet(qu.explanation || '', q), q)}`,
          crumb: (qu.isWrong ? '📕错题 · ' : '') + (mat ? mat.title.slice(0, 15) + '…' : ''),
          action: () => {
            closeModal('searchModal');
            switchMode('quiz');
            runtime.quizOnlyWrong = false;
            $('quizFolderFilter').value = 'all';
            $('quizMaterialFilter').value = 'all';
            $('quizTypeFilter').value = 'all';
            const allQs = getFilteredQuestions();
            const idx = allQs.findIndex((item) => item.id === qu.id);
            runtime.quizView = 'single';
            runtime.quizIdx = idx >= 0 ? idx : 0;
            renderQuizMode();
            pulseElement(`qcard_${qu.id}`);
          }
        });
      }
    });

    runtime.searchHits = hits;
    runtime.searchFocusIdx = 0;
    renderSearchResults();
  }

  function renderSearchResults() {
    const box = $('globalSearchResults');
    const hits = runtime.searchHits;
    if (hits.length === 0) {
      box.innerHTML = `<div class="empty">未找到匹配的网盘资料、笔记、考点或题目</div>`;
      return;
    }

    let currentGroup = '';
    let html = '';
    hits.forEach((h, idx) => {
      if (h.group !== currentGroup) {
        currentGroup = h.group;
        html += `<div class="cmd-group-label">${escHtml(currentGroup)}</div>`;
      }
      html += `
        <div class="cmd-item ${idx === runtime.searchFocusIdx ? 'focused' : ''}" data-cmd-idx="${idx}">
          <div style="min-width:0;flex:1">
            <div style="font-weight:700;font-size:13.5px;color:var(--ink)">${h.titleHtml}</div>
            <div class="muted" style="font-size:12px;margin-top:2px">${h.subHtml}</div>
          </div>
          <span class="tag" style="flex-shrink:0">${escHtml(h.crumb || '直达')}</span>
        </div>
      `;
    });
    box.innerHTML = html;
  }

  function pulseElement(elId) {
    setTimeout(() => {
      const el = $(elId);
      if (!el) return;
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      el.classList.remove('jump-flash');
      void el.offsetWidth;
      el.classList.add('jump-flash');
    }, 60);
  }

  // ==========================================================================
  // Zoom / Pan High-Definition Lightbox
  // ==========================================================================
  function openLightbox(items, startIdx = 0) {
    if (!items || !items.length) return;
    runtime.lbItems = items;
    runtime.lbIdx = Math.max(0, Math.min(startIdx, items.length - 1));
    resetLightboxTransform();
    $('lightboxOverlay').classList.remove('hidden');
    renderLightboxSlide();
  }

  function resetLightboxTransform() {
    runtime.lbScale = 1;
    runtime.lbRot = 0;
    runtime.lbTx = 0;
    runtime.lbTy = 0;
    applyLightboxTransform();
  }

  function applyLightboxTransform() {
    const img = $('lightboxImg');
    img.style.transform = `translate(${runtime.lbTx}px, ${runtime.lbTy}px) scale(${runtime.lbScale}) rotate(${runtime.lbRot}deg)`;
    $('lbScaleText').textContent = `${Math.round(runtime.lbScale * 100)}%`;
  }

  function renderLightboxSlide() {
    const item = runtime.lbItems[runtime.lbIdx];
    if (!item) return;
    $('lightboxImg').src = item.src;
    $('lbCaption').textContent = item.caption || '高清快照漫游';
    $('lbIndexBadge').textContent = `${runtime.lbIdx + 1} / ${runtime.lbItems.length}`;
    $('lbPrevBtn').disabled = runtime.lbItems.length <= 1;
    $('lbNextBtn').disabled = runtime.lbItems.length <= 1;
  }

  // ==========================================================================
  // Modal Workflows (Material, Folder, Cloze, Quiz, Batch, Backup)
  // ==========================================================================
  function closeModal(id) {
    const el = $(id);
    if (el) el.classList.add('hidden');
  }

  function populateModalFolderSelect(selectEl, selectedId, includeEmptyRoot = false) {
    const ordered = getOrderedFolders();
    let html = includeEmptyRoot ? `<option value="">（作为顶级分类夹）</option>` : '';
    html += ordered
      .map(
        ({ folder, depth }) =>
          `<option value="${escHtml(folder.id)}">${depth ? '　↳ ' : ''}${escHtml(folder.name)}</option>`
      )
      .join('');
    if (!ordered.length && !includeEmptyRoot) {
      html = `<option value="">默认未分类</option>`;
    }
    selectEl.innerHTML = html;
    if (selectedId != null && [...selectEl.options].some((o) => o.value === selectedId)) {
      selectEl.value = selectedId;
    }
  }

  function populateModalMaterialSelect(selectEl, selectedMatId) {
    const html =
      `<option value="">（不绑定特定网盘资料）</option>` +
      state.materials
        .map((m) => `<option value="${escHtml(m.id)}">${escHtml(m.title)}</option>`)
        .join('');
    selectEl.innerHTML = html;
    if (selectedMatId && [...selectEl.options].some((o) => o.value === selectedMatId)) {
      selectEl.value = selectedMatId;
    }
  }

  function openMaterialModal(editId = '') {
    runtime.editingMaterialId = editId;
    runtime.batchParsedDrafts = [];
    $('batchParsedBox').classList.add('hidden');
    $('rawSharePasteInput').value = '';

    const defaultFolder =
      state.ui.selectedFolderId && !['all', 'starred', 'recent'].includes(state.ui.selectedFolderId)
        ? state.ui.selectedFolderId
        : state.folders[0]
        ? state.folders[0].id
        : '';

    populateModalFolderSelect($('matFolderSelect'), defaultFolder);
    populateModalFolderSelect($('batchTargetFolderSelect'), defaultFolder);

    if (editId) {
      const mat = getMaterialById(editId);
      if (!mat) return;
      $('matModalTitle').textContent = '编辑网盘资料信息';
      $('smartPasteSection').classList.add('hidden');
      $('matTitleInput').value = mat.title;
      $('matFolderSelect').value = mat.folderId || defaultFolder;
      $('matUrlInput').value = mat.shareUrl || '';
      $('matPwdInput').value = mat.pwd || '';
      $('matTypeSelect').value = mat.resourceType || 'pdf';
      $('matInnerPathInput').value = mat.innerPath || '';
      $('matProgressModalInput').value = mat.progress || '';
      $('matStatusModalSelect').value = mat.status || 'todo';
      $('matTagsInput').value = (mat.tags || []).join(' ');
    } else {
      $('matModalTitle').textContent = '智能录入百度网盘备考资料';
      $('smartPasteSection').classList.remove('hidden');
      $('matTitleInput').value = '';
      $('matUrlInput').value = '';
      $('matPwdInput').value = '';
      $('matTypeSelect').value = 'pdf';
      $('matInnerPathInput').value = '';
      $('matProgressModalInput').value = 'P.001';
      $('matStatusModalSelect').value = 'todo';
      $('matTagsInput').value = '';
    }

    $('materialModal').classList.remove('hidden');
    setTimeout(() => {
      (editId ? $('matTitleInput') : $('rawSharePasteInput')).focus();
    }, 30);
  }

  function handleSmartParseTrigger() {
    const raw = $('rawSharePasteInput').value;
    const items = parseBaiduShareText(raw);
    if (items.length === 0) {
      toast('未检测到百度网盘分享链接，请粘贴包含 https://pan.baidu.com/... 的文本');
      return;
    }
    if (items.length === 1) {
      const it = items[0];
      $('batchParsedBox').classList.add('hidden');
      $('matTitleInput').value = it.title;
      $('matUrlInput').value = it.shareUrl;
      $('matPwdInput').value = it.pwd;
      $('matTypeSelect').value = it.resourceType;
      $('matProgressModalInput').value = it.resourceType === 'video' ? 'EP01 · 00:00' : 'P.001';
      toast(`已智能提取资料名${it.pwd ? '与提取码 [' + it.pwd + ']' : ''}`);
    } else {
      runtime.batchParsedDrafts = items;
      $('batchParsedCountBadge').textContent = `⚡ 已批量识别 ${items.length} 条百度网盘资料`;
      $('batchParsedList').innerHTML = items
        .map(
          (it, i) => `
          <div class="list-item" style="padding:8px 10px">
            <div class="row spread">
              <input type="text" value="${escHtml(it.title)}" data-batch-title="${i}" style="flex:1;border:1px solid var(--line);border-radius:6px;padding:4px 8px;font-size:12.5px;font-weight:600" />
              <select data-batch-type="${i}" class="filter-select" style="padding:4px 6px;font-size:12px">
                <option value="pdf" ${it.resourceType === 'pdf' ? 'selected' : ''}>PDF讲义</option>
                <option value="video" ${it.resourceType === 'video' ? 'selected' : ''}>音视频</option>
                <option value="image" ${it.resourceType === 'image' ? 'selected' : ''}>导图/图</option>
                <option value="folder" ${it.resourceType === 'folder' ? 'selected' : ''}>资料包</option>
              </select>
              <input type="text" class="mono" value="${escHtml(it.pwd)}" data-batch-pwd="${i}" placeholder="提取码" style="width:68px;border:1px solid var(--line);border-radius:6px;padding:4px 6px;font-size:12px" />
            </div>
            <div class="muted mono" style="font-size:11px;margin-top:4px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escHtml(it.shareUrl)}</div>
          </div>
        `
        )
        .join('');
      $('batchParsedBox').classList.remove('hidden');
      // Also pre-fill first item into single form for convenience
      $('matTitleInput').value = items[0].title;
      $('matUrlInput').value = items[0].shareUrl;
      $('matPwdInput').value = items[0].pwd;
      $('matTypeSelect').value = items[0].resourceType;
      toast(`已识别出 ${items.length} 条网盘链接，可点击「一键批量入库」！`);
    }
  }

  function openClozeModal(editId = '', prefillText = '') {
    runtime.editingClozeId = editId;
    const activeMat = getMaterialById(state.ui.selectedMaterialId);
    populateModalMaterialSelect($('clozeSourceMatSelect'), activeMat ? activeMat.id : '');

    if (editId) {
      const c = state.clozeCards.find((x) => x.id === editId);
      if (!c) return;
      $('clozeModalTitle').textContent = '编辑考点挖空背诵卡';
      $('clozeTitleInput').value = c.title;
      $('clozeSourceMatSelect').value = c.materialId || '';
      $('clozeAnchorInput').value = c.anchor || '';
      $('clozeTagsInput').value = (c.tags || []).join(' ');
      $('clozeContentInput').value = c.content;
    } else {
      $('clozeModalTitle').textContent = '新增考点挖空背诵卡';
      const cleanPrefill = String(prefillText || '').trim();
      const firstLine = cleanPrefill.split(/\r?\n/)[0].replace(/^\[[^\]]+\]\s*[★❓•·\s]*/, '').slice(0, 26);
      $('clozeTitleInput').value = firstLine ? `${firstLine}` : '';
      $('clozeAnchorInput').value = activeMat ? activeMat.progress || '' : '';
      $('clozeTagsInput').value = activeMat ? (activeMat.tags || []).slice(0, 2).join(' ') : '';
      $('clozeContentInput').value = cleanPrefill;
    }
    $('clozeModal').classList.remove('hidden');
    setTimeout(() => $('clozeContentInput').focus(), 30);
  }

  function syncQuizModalTypeUI() {
    const tp = $('qTypeSelect').value;
    const isSubj = tp === 'subjective';
    $('qOptionsEditorBox').classList.toggle('hidden', isSubj);
    $('qChoiceAnswerField').querySelector('label').textContent = isSubj
      ? '核心结论 / 简短答案摘要（可选）'
      : '标准答案（单选如 B，多选如 ACD）*';
  }

  function renderQuizModalStemPreview() {
    const src = MediaDB.resolveSrc(runtime.quizModalStemAsset, runtime.quizModalStemMediaId);
    const wrap = $('qStemImgPreviewWrap');
    if (src) {
      $('qStemImgPreview').src = src;
      wrap.classList.remove('hidden');
    } else {
      wrap.classList.add('hidden');
    }
  }

  function openQuizModal(editId = '', prefillStem = '') {
    runtime.editingQuizId = editId;
    const activeMat = getMaterialById(state.ui.selectedMaterialId);
    populateModalMaterialSelect($('qSourceMatSelect'), activeMat ? activeMat.id : '');

    if (editId) {
      const q = state.questions.find((x) => x.id === editId);
      if (!q) return;
      $('quizModalTitle').textContent = '编辑自测题';
      $('qTypeSelect').value = q.type || 'single';
      $('qSourceMatSelect').value = q.materialId || '';
      $('qAnchorInput').value = q.anchor || '';
      $('qAnswerInput').value = q.answer || '';
      $('qStemInput').value = q.stem || '';
      $('qOptionsTextarea').value = (q.options || []).join('\n');
      $('qExplainInput').value = q.explanation || '';
      runtime.quizModalStemAsset = q.stemImgAsset || '';
      runtime.quizModalStemMediaId = q.stemImgMediaId || '';
    } else {
      $('quizModalTitle').textContent = '录入配套自测题 / 看图真题';
      $('qTypeSelect').value = prefillStem ? 'subjective' : 'single';
      $('qAnchorInput').value = activeMat ? activeMat.progress || '' : '';
      $('qAnswerInput').value = '';
      $('qStemInput').value = prefillStem || '';
      $('qOptionsTextarea').value = 'A. \nB. \nC. \nD. ';
      $('qExplainInput').value = '';
      runtime.quizModalStemAsset = '';
      runtime.quizModalStemMediaId = '';
    }
    syncQuizModalTypeUI();
    renderQuizModalStemPreview();
    $('quizModal').classList.remove('hidden');
  }

  // ---------- Attach Gallery / Paste Images ----------
  async function addImageFilesToActiveMaterial(files) {
    const mat = getMaterialById(state.ui.selectedMaterialId);
    if (!mat) {
      toast('请先在左侧选择或新建一份网盘资料');
      return;
    }
    mat.gallery = Array.isArray(mat.gallery) ? mat.gallery : [];
    let added = 0;
    for (const file of files) {
      if (!file || !file.type.startsWith('image/')) continue;
      const dataUrl = await fileToDataUrl(file);
      const mId = uid('med');
      await MediaDB.put(mId, dataUrl, file.name);
      const baseCaption = file.name && file.name !== 'image.png'
        ? file.name.replace(/\.[^.]+$/, '')
        : `${mat.progress ? mat.progress + ' · ' : ''}学习截屏快照`;
      mat.gallery.unshift({
        id: uid('img'),
        caption: baseCaption,
        assetSrc: '',
        mediaId: mId,
        createdAt: Date.now()
      });
      added++;
    }
    if (added > 0) {
      mat.updatedAt = Date.now();
      saveState();
      renderStudio();
      toast(`已存入 ${added} 张高清快照（点击可滚轮无极缩放）`);
    }
  }

  // ==========================================================================
  // Event Listeners Wiring
  // ==========================================================================
  function bindEvents() {
    // Mode navigation
    document.querySelectorAll('.mode-btn').forEach((btn) => {
      btn.addEventListener('click', () => switchMode(btn.dataset.mode));
    });

    // Top quick actions
    $('openSearchBtn').addEventListener('click', openGlobalSearch);
    $('openSmartAddBtn').addEventListener('click', () => openMaterialModal(''));
    if ($('openMountFolderBtn')) {
      $('openMountFolderBtn').addEventListener('click', () => {
        if (!window.location.protocol.startsWith('http')) {
          toast('请通过 start.bat 或 http://127.0.0.1:8110 打开以使用本地文件夹直读');
          return;
        }
        $('mountPreviewBox').classList.add('hidden');
        runtime.mountScannedFiles = [];
        $('mountFolderModal').classList.remove('hidden');
        setTimeout(() => $('mountFolderPathInput').focus(), 40);
      });
    }
    if ($('scanLocalFolderBtn')) {
      $('scanLocalFolderBtn').addEventListener('click', async () => {
        const rawPath = $('mountFolderPathInput').value.trim();
        if (!rawPath) {
          toast('请先粘贴本地文件夹路径');
          return;
        }
        try {
          const resp = await fetch('/api/scan-folder', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ folderPath: rawPath })
          });
          const data = await resp.json();
          if (!data.ok) {
            toast(data.error || '扫描失败');
            return;
          }
          runtime.mountScannedFiles = data.files || [];
          $('mountCountBadge').textContent = `扫描到 ${runtime.mountScannedFiles.length} 个可读文件`;
          $('mountTargetFolderName').value = data.folderName || '本地挂载资料';
          $('mountFileList').innerHTML = runtime.mountScannedFiles.length
            ? runtime.mountScannedFiles
                .map(
                  (f) =>
                    `<div class="list-item" style="padding:8px 12px;display:flex;justify-content:space-between;align-items:center;gap:8px">
                      <span style="font-size:13px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escHtml(f.title)}</span>
                      <span class="tag mono">${escHtml(f.ext)}</span>
                    </div>`
                )
                .join('')
            : '<div class="empty">该目录下未发现支持的 PDF / Word / 视频 / 图片文件</div>';
          $('mountPreviewBox').classList.remove('hidden');
        } catch (err) {
          toast('无法连接本地服务，请确认 app.py / start.bat 正在运行');
        }
      });
    }
    if ($('confirmMountFolderBtn')) {
      $('confirmMountFolderBtn').addEventListener('click', () => {
        if (!runtime.mountScannedFiles.length) {
          toast('没有可挂载的文件');
          return;
        }
        const fldName = $('mountTargetFolderName').value.trim() || '本地挂载资料';
        let fld = state.folders.find((f) => f.name === fldName);
        if (!fld) {
          fld = { id: uid('fld'), name: fldName, parentId: '' };
          state.folders.unshift(fld);
        }
        const existingPaths = new Set(state.materials.map((m) => m.localFilePath).filter(Boolean));
        let addedCount = 0;
        let firstId = '';
        runtime.mountScannedFiles.forEach((f) => {
          if (existingPaths.has(f.localFilePath)) return;
          const mId = uid('mat');
          if (!firstId) firstId = mId;
          state.materials.unshift({
            id: mId,
            title: f.title,
            shareUrl: '',
            pwd: '',
            resourceType: f.resourceType || 'pdf',
            folderId: fld.id,
            innerPath: f.innerPath || f.title,
            localFilePath: f.localFilePath,
            progress: 'P.001',
            status: 'todo',
            starred: false,
            tags: ['本地挂载', f.ext.replace('.', '').toUpperCase()],
            notes: '',
            gallery: [],
            updatedAt: Date.now()
          });
          addedCount++;
        });
        state.ui.selectedFolderId = fld.id;
        if (firstId) state.ui.selectedMaterialId = firstId;
        saveState();
        populateFilterSelects();
        closeModal('mountFolderModal');
        switchMode('studio');
        renderStudio();
        toast(`成功挂载 ${addedCount} 份本地资料，点击即可直接阅读！`);
      });
    }
    $('sideQuickAddBtn').addEventListener('click', () => openMaterialModal(''));
    $('emptyAddMatBtn').addEventListener('click', () => openMaterialModal(''));
    $('matrixAddBtn').addEventListener('click', () => openMaterialModal(''));
    $('openBackupBtn').addEventListener('click', () => $('backupModal').classList.remove('hidden'));
    if ($('openMobileSyncBtn')) {
      $('openMobileSyncBtn').addEventListener('click', async () => {
        $('mobileSyncModal').classList.remove('hidden');
        if (isLocalPythonServer()) {
          try {
            const resp = await fetch('/api/lan-info');
            const info = await resp.json();
            if (info && info.ok && info.mobileUrl) {
              $('lanMobileUrlInput').value = info.mobileUrl;
            }
          } catch (_) {}
        }
      });
    }
    if ($('copyGhUrlBtn')) {
      $('copyGhUrlBtn').addEventListener('click', () => {
        copyText($('ghPagesUrlInput').value, '已复制永久在线网址，快发给手机/iPad 微信吧！');
      });
    }
    if ($('copyLanUrlBtn')) {
      $('copyLanUrlBtn').addEventListener('click', () => {
        copyText($('lanMobileUrlInput').value, '已复制局域网网址，快发给微信文件传输助手吧！');
      });
    }
    if ($('manualPullSyncBtn')) {
      $('manualPullSyncBtn').addEventListener('click', async () => {
        const pulled = await pullLatestFromServer(true);
        if (pulled) {
          toast('✓ 已同步到最新跨端进度！');
        } else {
          toast('当前已是最新学习进度');
        }
      });
    }

    // Seed banner actions
    $('dismissSeedBannerBtn').addEventListener('click', () => {
      state.seedBannerDismissed = true;
      saveState();
    });
    $('clearSeedBtn').addEventListener('click', async () => {
      if (!confirm('确定清空当前示例演示数据，开启空白网盘研习舱吗？')) return;
      await MediaDB.clearAll();
      state = createEmptyWorkspace();
      saveState();
      switchMode('studio');
      openMaterialModal('');
      toast('已开启纯净研习舱，请粘贴你的第一条百度网盘资料');
    });

    // Close modal buttons & backdrop click
    document.querySelectorAll('[data-close-modal]').forEach((btn) => {
      btn.addEventListener('click', () => closeModal(btn.dataset.closeModal));
    });
    document.querySelectorAll('.modal-backdrop').forEach((bd) => {
      bd.addEventListener('click', (e) => {
        if (e.target === bd) bd.classList.add('hidden');
      });
    });

    // Studio sidebar collapse & mobile pane tabs
    $('collapseLeftBtn').addEventListener('click', () => {
      state.ui.leftCollapsed = true;
      saveState();
      applyStudioPaneCollapse();
    });
    $('expandLeftBtn').addEventListener('click', () => {
      state.ui.leftCollapsed = false;
      saveState();
      applyStudioPaneCollapse();
    });
    $('collapseRightBtn').addEventListener('click', () => {
      state.ui.rightCollapsed = true;
      saveState();
      applyStudioPaneCollapse();
    });
    $('expandRightBtn').addEventListener('click', () => {
      state.ui.rightCollapsed = false;
      saveState();
      applyStudioPaneCollapse();
    });
    $('mobilePaneBar').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-mpane]');
      if (!btn) return;
      runtime.mobilePane = btn.dataset.mpane;
      applyStudioPaneCollapse();
    });

    // Folder tree clicks & CRUD
    $('folderTree').addEventListener('click', (e) => {
      const editBtn = e.target.closest('[data-edit-folder]');
      if (editBtn) {
        e.stopPropagation();
        const fld = getFolderById(editBtn.dataset.editFolder);
        if (!fld) return;
        runtime.editingFolderId = fld.id;
        $('folderModalTitle').textContent = '编辑资料分类夹';
        $('folderNameInput').value = fld.name;
        populateModalFolderSelect($('folderParentSelect'), fld.parentId || '', true);
        // Prevent self-parenting
        [...$('folderParentSelect').options].forEach((o) => {
          if (o.value === fld.id) o.disabled = true;
        });
        $('folderModal').classList.remove('hidden');
        return;
      }
      const delBtn = e.target.closest('[data-del-folder]');
      if (delBtn) {
        e.stopPropagation();
        const fld = getFolderById(delBtn.dataset.delFolder);
        if (!fld) return;
        if (!confirm(`确定删除分类夹「${fld.name}」吗？（文件夹内的网盘资料将保留）`)) return;
        state.folders = state.folders.filter((f) => f.id !== fld.id);
        state.folders.forEach((f) => {
          if (f.parentId === fld.id) f.parentId = '';
        });
        if (state.ui.selectedFolderId === fld.id) state.ui.selectedFolderId = 'all';
        saveState();
        renderStudio();
        toast('已删除分类夹');
        return;
      }
      const item = e.target.closest('.folder-item[data-fid]');
      if (item) {
        state.ui.selectedFolderId = item.dataset.fid;
        saveState();
        renderStudio();
      }
    });

    $('addFolderBtn').addEventListener('click', () => {
      runtime.editingFolderId = '';
      $('folderModalTitle').textContent = '新建资料分类夹';
      $('folderNameInput').value = '';
      const curParent =
        state.ui.selectedFolderId && !['all', 'starred', 'recent'].includes(state.ui.selectedFolderId)
          ? state.ui.selectedFolderId
          : '';
      populateModalFolderSelect($('folderParentSelect'), curParent, true);
      $('folderModal').classList.remove('hidden');
      setTimeout(() => $('folderNameInput').focus(), 30);
    });

    $('saveFolderBtn').addEventListener('click', () => {
      const name = $('folderNameInput').value.trim();
      if (!name) {
        toast('请输入分类夹名称');
        return;
      }
      const parentId = $('folderParentSelect').value || '';
      if (runtime.editingFolderId) {
        const fld = getFolderById(runtime.editingFolderId);
        if (fld) {
          fld.name = name;
          fld.parentId = parentId === fld.id ? '' : parentId;
        }
      } else {
        const newFld = { id: uid('fld'), name, parentId };
        state.folders.push(newFld);
        state.ui.selectedFolderId = newFld.id;
      }
      saveState();
      closeModal('folderModal');
      renderStudio();
      toast('分类夹已保存');
    });

    // Sidebar filter chips & material selection
    $('typeFilterRow').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-type]');
      if (!btn) return;
      runtime.sideTypeFilter = btn.dataset.type;
      renderStudio();
    });
    $('statusFilterRow').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-status]');
      if (!btn) return;
      runtime.sideStatusFilter = btn.dataset.status;
      renderStudio();
    });
    $('resetSideFiltersBtn').addEventListener('click', () => {
      state.ui.selectedFolderId = 'all';
      runtime.sideTypeFilter = 'all';
      runtime.sideStatusFilter = 'all';
      saveState();
      renderStudio();
    });
    $('emptyResetFilterBtn').addEventListener('click', () => {
      state.ui.selectedFolderId = 'all';
      runtime.sideTypeFilter = 'all';
      runtime.sideStatusFilter = 'all';
      saveState();
      renderStudio();
    });
    $('sideMaterialList').addEventListener('click', (e) => {
      const card = e.target.closest('[data-select-mat]');
      if (!card) return;
      runtime.mobilePane = 'center';
      selectMaterial(card.dataset.selectMat, false);
    });

    // Center Material Hero Actions
    $('mhStarBtn').addEventListener('click', () => {
      const mat = getMaterialById(state.ui.selectedMaterialId);
      if (!mat) return;
      mat.starred = !mat.starred;
      saveState();
      renderStudio();
      toast(mat.starred ? '★ 已加入星标重点资料' : '已取消星标');
    });

    $('mhStatusBtn').addEventListener('click', () => {
      const mat = getMaterialById(state.ui.selectedMaterialId);
      if (!mat) return;
      const order = ['todo', 'doing', 'done'];
      mat.status = order[(order.indexOf(mat.status || 'todo') + 1) % order.length];
      mat.updatedAt = Date.now();
      saveState();
      renderStudio();
    });

    $('mhOpenPanBtn').addEventListener('click', () => {
      const mat = getMaterialById(state.ui.selectedMaterialId);
      launchBaiduPan(mat);
    });

    $('mhPwdBadge').addEventListener('click', () => {
      const mat = getMaterialById(state.ui.selectedMaterialId);
      if (mat && mat.pwd) copyText(mat.pwd, `已复制提取码：${mat.pwd}`);
    });

    $('mhCopyShareBtn').addEventListener('click', () => {
      const mat = getMaterialById(state.ui.selectedMaterialId);
      if (!mat) return;
      const fullUrl = buildPanAutoPwdUrl(mat.shareUrl, mat.pwd);
      const txt = `通过百度网盘分享的文件：${mat.title}\n链接：${fullUrl}${mat.pwd ? `\n提取码：${mat.pwd}` : ''}${mat.innerPath ? `\n网盘内路径：${mat.innerPath}` : ''}`;
      copyText(txt, '已复制完整百度网盘分享口令');
    });

    $('mhEditBtn').addEventListener('click', () => {
      if (state.ui.selectedMaterialId) openMaterialModal(state.ui.selectedMaterialId);
    });

    $('mhDeleteBtn').addEventListener('click', () => {
      const mat = getMaterialById(state.ui.selectedMaterialId);
      if (!mat) return;
      if (!confirm(`确定删除网盘资料「${mat.title}」吗？`)) return;
      state.materials = state.materials.filter((m) => m.id !== mat.id);
      state.ui.selectedMaterialId = state.materials[0] ? state.materials[0].id : '';
      saveState();
      renderStudio();
      toast('已删除该网盘资料');
    });

    $('mhProgressInput').addEventListener('change', (e) => {
      const mat = getMaterialById(state.ui.selectedMaterialId);
      if (!mat) return;
      mat.progress = e.target.value.trim();
      mat.updatedAt = Date.now();
      saveState();
      renderSidebarMaterialList(getFilteredSidebarMaterials());
      toast(`学习定位已更新为：${mat.progress || '未设置'}`);
    });

    $('mhStepPlusBtn').addEventListener('click', () => {
      const mat = getMaterialById(state.ui.selectedMaterialId);
      if (!mat) return;
      mat.progress = stepProgressString(mat.progress, 1);
      if (mat.status === 'todo') mat.status = 'doing';
      $('mhProgressInput').value = mat.progress;
      saveState();
      renderStudio();
      toast(`进度 +1 → ${mat.progress}`);
    });

    $('mhStepMinusBtn').addEventListener('click', () => {
      const mat = getMaterialById(state.ui.selectedMaterialId);
      if (!mat) return;
      mat.progress = stepProgressString(mat.progress, -1);
      $('mhProgressInput').value = mat.progress;
      saveState();
      renderStudio();
    });

    // Subview tabs & practice shortcuts
    $('stageSubtabGroup').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-subview]');
      if (!btn) return;
      runtime.studioSubview = btn.dataset.subview;
      renderStudio();
    });

    $('jumpPracticeClozeBtn').addEventListener('click', () => {
      const mId = state.ui.selectedMaterialId;
      switchMode('cloze');
      if (mId) $('clozeMaterialFilter').value = mId;
      runtime.clozeIdx = 0;
      renderClozeMode();
    });

    $('jumpPracticeQuizBtn').addEventListener('click', () => {
      const mId = state.ui.selectedMaterialId;
      switchMode('quiz');
      runtime.quizOnlyWrong = false;
      if (mId) $('quizMaterialFilter').value = mId;
      runtime.quizIdx = 0;
      renderQuizMode();
    });

    // Companion viewer file input & toolbar delegation
    $('companionFileInput').addEventListener('change', (e) => {
      const file = e.target.files && e.target.files[0];
      if (file) openLocalCompanionFile(file);
      e.target.value = '';
    });

    $('companionPlayerWrap').addEventListener('click', async (e) => {
      if (e.target.closest('#closeCompanionBtn')) {
        closeLocalCompanion();
        return;
      }
      if (e.target.closest('#togglePdfTallBtn')) {
        runtime.companionTallPdf = !runtime.companionTallPdf;
        renderCompanionPlayer();
        return;
      }
      const rateBtn = e.target.closest('[data-rate]');
      if (rateBtn) {
        const mediaEl = $('companionMediaEl');
        if (mediaEl) {
          const r = parseFloat(rateBtn.dataset.rate);
          mediaEl.playbackRate = r;
          toast(`播放倍速已切换为 ${r}x`);
        }
        return;
      }
      if (e.target.closest('#grabMediaTimeBtn')) {
        const mediaEl = $('companionMediaEl');
        if (mediaEl) {
          const ts = formatDuration(mediaEl.currentTime);
          insertIntoScratchpad(`[${ts}] `);
          toast(`已抓取当前播放时间戳 [${ts}] 记入右侧笔记`);
        }
        return;
      }
      if (e.target.closest('#captureVideoFrameBtn')) {
        const video = $('companionMediaEl');
        if (video && video.videoWidth) {
          const canvas = document.createElement('canvas');
          canvas.width = video.videoWidth;
          canvas.height = video.videoHeight;
          canvas.getContext('2d').drawImage(video, 0, 0);
          const dataUrl = canvas.toDataURL('image/jpeg', 0.9);
          const mat = getMaterialById(state.ui.selectedMaterialId);
          if (mat) {
            const mId = uid('med');
            const ts = formatDuration(video.currentTime);
            await MediaDB.put(mId, dataUrl, `frame_${ts}.jpg`);
            mat.gallery = mat.gallery || [];
            mat.gallery.unshift({
              id: uid('img'),
              caption: `视频板书截帧 · ${ts}`,
              assetSrc: '',
              mediaId: mId,
              createdAt: Date.now()
            });
            saveState();
            renderStudio();
            toast(`已截取 [${ts}] 视频画面存入导图画廊`);
          }
        } else {
          toast('请待视频画面加载后再截屏');
        }
        return;
      }
      if (e.target.closest('#zoomCompanionImgBtn')) {
        openLightbox([{ src: runtime.companionUrl, caption: runtime.companionName }], 0);
      }
    });

    // Gallery upload, drag-drop, Ctrl+V paste & card clicks
    $('galleryUploadInput').addEventListener('change', async (e) => {
      const files = [...(e.target.files || [])];
      if (files.length) await addImageFilesToActiveMaterial(files);
      e.target.value = '';
    });

    const dz = $('pasteDropzone');
    dz.addEventListener('dragover', (e) => {
      e.preventDefault();
      dz.classList.add('dragover');
    });
    dz.addEventListener('dragleave', () => dz.classList.remove('dragover'));
    dz.addEventListener('drop', async (e) => {
      e.preventDefault();
      dz.classList.remove('dragover');
      const files = [...(e.dataTransfer.files || [])].filter((f) => f.type.startsWith('image/'));
      if (files.length) await addImageFilesToActiveMaterial(files);
    });

    // Global paste handler for screenshots (Question modal stem OR Studio gallery)
    document.addEventListener('paste', async (e) => {
      const items = [...((e.clipboardData && e.clipboardData.items) || [])];
      const imgItem = items.find((it) => it.type && it.type.startsWith('image/'));
      if (!imgItem) return;
      const file = imgItem.getAsFile();
      if (!file) return;

      // Case 1: Quiz Modal is open -> attach as question stem screenshot
      if (!$('quizModal').classList.contains('hidden')) {
        e.preventDefault();
        const dataUrl = await fileToDataUrl(file);
        const mId = uid('med');
        await MediaDB.put(mId, dataUrl, 'quiz_stem.png');
        runtime.quizModalStemAsset = '';
        runtime.quizModalStemMediaId = mId;
        renderQuizModalStemPreview();
        toast('已粘贴题干截图！');
        return;
      }

      // Case 2: Studio mode active -> attach to current material's gallery
      if (runtime.activeMode === 'studio' && state.ui.selectedMaterialId) {
        e.preventDefault();
        await addImageFilesToActiveMaterial([file]);
      }
    });

    $('galleryGrid').addEventListener('click', async (e) => {
      const mat = getMaterialById(state.ui.selectedMaterialId);
      if (!mat) return;
      const renBtn = e.target.closest('[data-rename-img]');
      if (renBtn) {
        const g = (mat.gallery || []).find((x) => x.id === renBtn.dataset.renameImg);
        if (!g) return;
        const nextCap = prompt('修改导图/截屏备注说明：', g.caption || '');
        if (nextCap !== null) {
          g.caption = nextCap.trim() || '未命名快照';
          saveState();
          renderStudio();
        }
        return;
      }
      const delBtn = e.target.closest('[data-del-img]');
      if (delBtn) {
        const g = (mat.gallery || []).find((x) => x.id === delBtn.dataset.delImg);
        if (!g) return;
        if (!confirm('确定删除这张快照图片吗？')) return;
        if (g.mediaId) await MediaDB.remove(g.mediaId);
        mat.gallery = mat.gallery.filter((x) => x.id !== g.id);
        saveState();
        renderStudio();
        toast('已移除图片');
        return;
      }
      const openWrap = e.target.closest('[data-open-lb]');
      if (openWrap) {
        const idx = parseInt(openWrap.dataset.openLb, 10) || 0;
        const lbItems = (mat.gallery || [])
          .map((g) => ({
            src: MediaDB.resolveSrc(g.assetSrc, g.mediaId),
            caption: `${mat.title} · ${g.caption || ''}`
          }))
          .filter((x) => x.src);
        openLightbox(lbItems, idx);
      }
    });

    // Studio inline Cloze & Quiz buttons
    $('addMatClozeBtn').addEventListener('click', () => openClozeModal(''));
    $('clozeModeAddBtn').addEventListener('click', () => openClozeModal(''));
    $('matRevealAllClozeBtn').addEventListener('click', () => {
      runtime.matClozeAllRevealed = !runtime.matClozeAllRevealed;
      renderStudio();
    });

    $('addMatQuizBtn').addEventListener('click', () => openQuizModal(''));
    $('quizAddSingleBtn').addEventListener('click', () => openQuizModal(''));

    const openBatchQuizFn = () => {
      populateModalMaterialSelect($('batchQuizMatSelect'), state.ui.selectedMaterialId || '');
      $('batchQuizAnchorInput').value = '';
      $('batchQuizRawInput').value = '';
      $('batchQuizModal').classList.remove('hidden');
    };
    $('openBatchImportQuizBtn').addEventListener('click', openBatchQuizFn);
    $('quizBatchImportBtn').addEventListener('click', openBatchQuizFn);

    // Right Pane Scratchpad & Crystallizer
    const scratchTa = $('scratchTextarea');
    scratchTa.addEventListener('input', () => {
      const mat = getMaterialById(state.ui.selectedMaterialId);
      if (!mat) return;
      mat.notes = scratchTa.value;
      mat.updatedAt = Date.now();
      saveState();
      $('scratchCharCount').textContent = `${mat.notes.length} 字`;
      const nowStr = new Date().toTimeString().slice(0, 8);
      $('scratchSaveStatus').textContent = `已保存 ${nowStr}`;
    });

    const captureScratchSelection = () => {
      const s = scratchTa.selectionStart;
      const e = scratchTa.selectionEnd;
      if (typeof s === 'number' && typeof e === 'number' && e > s) {
        runtime.scratchSelText = scratchTa.value.slice(s, e).trim();
        $('selectionHint').textContent = `✨ 已选中 ${runtime.scratchSelText.length} 字 · 点击右侧一键结晶：`;
      } else {
        runtime.scratchSelText = '';
        $('selectionHint').textContent = '🪄 划选下方笔记文字可一键结晶：';
      }
    };
    ['select', 'mouseup', 'keyup'].forEach((ev) => scratchTa.addEventListener(ev, captureScratchSelection));

    function insertIntoScratchpad(snippet) {
      const mat = getMaterialById(state.ui.selectedMaterialId);
      if (!mat) return;
      state.ui.rightCollapsed = false;
      applyStudioPaneCollapse();
      const start = scratchTa.selectionStart || scratchTa.value.length;
      const end = scratchTa.selectionEnd || scratchTa.value.length;
      const prefix = start > 0 && !scratchTa.value.slice(0, start).endsWith('\n') ? '\n' : '';
      const inserted = prefix + snippet;
      scratchTa.value = scratchTa.value.slice(0, start) + inserted + scratchTa.value.slice(end);
      mat.notes = scratchTa.value;
      saveState();
      $('scratchCharCount').textContent = `${mat.notes.length} 字`;
      scratchTa.focus();
      const pos = start + inserted.length;
      scratchTa.setSelectionRange(pos, pos);
    }

    $('insPageAnchorBtn').addEventListener('click', () => {
      const mat = getMaterialById(state.ui.selectedMaterialId);
      const anchor = mat && mat.progress ? mat.progress.split('/')[0].trim() : 'P.__';
      insertIntoScratchpad(`[${anchor}] `);
    });

    $('insTimeAnchorBtn').addEventListener('click', () => {
      const mediaEl = $('companionMediaEl');
      if (mediaEl && typeof mediaEl.currentTime === 'number') {
        insertIntoScratchpad(`[${formatDuration(mediaEl.currentTime)}] `);
      } else {
        insertIntoScratchpad(`[00:00] `);
      }
    });

    $('insKeyMarkBtn').addEventListener('click', () => insertIntoScratchpad('★ 核心考点：'));
    $('insTodoMarkBtn').addEventListener('click', () => insertIntoScratchpad('❓ 待回看查证：'));

    $('selToClozeBtn').addEventListener('click', () => {
      const text = runtime.scratchSelText || scratchTa.value.trim();
      if (!text) {
        toast('请先在随手记中输入或划选一段重点文字');
        return;
      }
      openClozeModal('', text);
    });

    $('selToQuizBtn').addEventListener('click', () => {
      const text = runtime.scratchSelText || scratchTa.value.trim();
      openQuizModal('', text);
    });

    // ---------- Delegated Interactive Clicks (Cloze Blanks, Quiz Options, Source Jumps) ----------
    document.addEventListener('click', (e) => {
      // 1. Cloze mask toggle
      const maskEl = e.target.closest('.cloze-mask[data-card-id]');
      if (maskEl) {
        const cId = maskEl.dataset.cardId;
        const bIdx = parseInt(maskEl.dataset.blankIdx, 10);
        if (!runtime.clozeCardRevealedMap[cId]) runtime.clozeCardRevealedMap[cId] = new Set();
        const set = runtime.clozeCardRevealedMap[cId];
        if (set.has(bIdx)) set.delete(bIdx);
        else set.add(bIdx);
        if (runtime.activeMode === 'studio') renderStudio();
        if (runtime.activeMode === 'cloze') renderClozeMode();
        return;
      }

      // 2. Source material jump chip
      const jumpBtn = e.target.closest('[data-jump-mat]');
      if (jumpBtn) {
        runtime.mobilePane = 'center';
        selectMaterial(jumpBtn.dataset.jumpMat, true);
        pulseElement('materialHeroCard');
        toast('已溯源定位到对应百度网盘资料');
        return;
      }

      // 3. Edit / Delete Cloze card
      const editClz = e.target.closest('[data-edit-cloze]');
      if (editClz) {
        openClozeModal(editClz.dataset.editCloze);
        return;
      }
      const delClz = e.target.closest('[data-del-cloze]');
      if (delClz) {
        if (!confirm('确定删除这张考点卡片吗？')) return;
        state.clozeCards = state.clozeCards.filter((c) => c.id !== delClz.dataset.delCloze);
        saveState();
        if (runtime.activeMode === 'studio') renderStudio();
        if (runtime.activeMode === 'cloze') renderClozeMode();
        toast('考点卡已删除');
        return;
      }

      // 4. Rate Cloze Mastery
      const rateBtn = e.target.closest('[data-rate-cloze]');
      if (rateBtn) {
        const card = state.clozeCards.find((c) => c.id === rateBtn.dataset.rateCloze);
        if (card) {
          card.mastery = parseInt(rateBtn.dataset.rate, 10) || 0;
          card.updatedAt = Date.now();
          saveState();
          if (!rateBtn.dataset.stay && runtime.clozeView === 'card') {
            runtime.clozeIdx += 1;
          }
          renderClozeMode();
        }
        return;
      }

      // 5. Quiz Option Click
      const optBtn = e.target.closest('[data-q-opt]');
      if (optBtn) {
        const q = state.questions.find((x) => x.id === optBtn.dataset.qOpt);
        if (!q) return;
        const sess = getQuizSession(q.id);
        if (sess.revealed) return; // locked once revealed until reset
        const key = optBtn.dataset.optKey;
        if (q.type === 'single') {
          sess.selected.clear();
          sess.selected.add(key);
        } else {
          if (sess.selected.has(key)) sess.selected.delete(key);
          else sess.selected.add(key);
        }
        if (runtime.activeMode === 'studio') renderStudio();
        if (runtime.activeMode === 'quiz') renderQuizMode();
        return;
      }

      // 6. Quiz Reveal Answer
      const revBtn = e.target.closest('[data-q-reveal]');
      if (revBtn) {
        revealQuestionById(revBtn.dataset.qReveal);
        return;
      }

      // 7. Quiz Re-hide
      const rehideBtn = e.target.closest('[data-q-rehide]');
      if (rehideBtn) {
        const sess = getQuizSession(rehideBtn.dataset.qRehide);
        sess.revealed = false;
        sess.selected.clear();
        if (runtime.activeMode === 'studio') renderStudio();
        if (runtime.activeMode === 'quiz') renderQuizMode();
        return;
      }

      // 8. Subjective Self-Mark
      const selfMarkBtn = e.target.closest('[data-q-selfmark]');
      if (selfMarkBtn) {
        const q = state.questions.find((x) => x.id === selfMarkBtn.dataset.qSelfmark);
        if (q) {
          q.attempts = (q.attempts || 0) + 1;
          if (selfMarkBtn.dataset.mark === 'wrong') {
            q.isWrong = true;
            toast('已归入错题本，后续可开启「只刷错题本」二刷');
          } else {
            toast('太棒了！已记录作答掌握');
          }
          saveState();
          if (runtime.activeMode === 'studio') renderStudio();
          if (runtime.activeMode === 'quiz') renderQuizMode();
        }
        return;
      }

      // 9. Graduate from Wrong Book
      const gradBtn = e.target.closest('[data-q-graduate]');
      if (gradBtn) {
        const q = state.questions.find((x) => x.id === gradBtn.dataset.qGraduate);
        if (q) {
          q.isWrong = false;
          saveState();
          if (runtime.activeMode === 'studio') renderStudio();
          if (runtime.activeMode === 'quiz') renderQuizMode();
          toast('⚔️ 已斩题移出错题本！');
        }
        return;
      }

      // 10. Edit / Delete Question
      const editQ = e.target.closest('[data-edit-quiz]');
      if (editQ) {
        openQuizModal(editQ.dataset.editQuiz);
        return;
      }
      const delQ = e.target.closest('[data-del-quiz]');
      if (delQ) {
        if (!confirm('确定删除这道题目吗？')) return;
        state.questions = state.questions.filter((x) => x.id !== delQ.dataset.delQuiz);
        saveState();
        if (runtime.activeMode === 'studio') renderStudio();
        if (runtime.activeMode === 'quiz') renderQuizMode();
        toast('题目已删除');
        return;
      }

      // 11. Single Stem Image Zoom
      const zoomImg = e.target.closest('[data-zoom-single]');
      if (zoomImg) {
        openLightbox(
          [{ src: zoomImg.dataset.zoomSingle, caption: zoomImg.dataset.zoomCaption || '题目附图' }],
          0
        );
        return;
      }

      // 12. Matrix actions
      const copyPwdEl = e.target.closest('[data-copy-pwd]');
      if (copyPwdEl) {
        copyText(copyPwdEl.dataset.copyPwd, `已复制提取码：${copyPwdEl.dataset.copyPwd}`);
        return;
      }
      const cycleStEl = e.target.closest('[data-cycle-status]');
      if (cycleStEl) {
        const m = getMaterialById(cycleStEl.dataset.cycleStatus);
        if (m) {
          const order = ['todo', 'doing', 'done'];
          m.status = order[(order.indexOf(m.status || 'todo') + 1) % order.length];
          saveState();
          renderMatrixMode();
        }
        return;
      }
      const launchEl = e.target.closest('[data-launch-pan]');
      if (launchEl) {
        launchBaiduPan(getMaterialById(launchEl.dataset.launchPan));
      }
    });

    // Save subjective draft text live
    document.addEventListener('input', (e) => {
      if (e.target && e.target.dataset && e.target.dataset.qDraft) {
        const sess = getQuizSession(e.target.dataset.qDraft);
        sess.draft = e.target.value;
      }
    });

    // ---------- Material Smart Parser Modal Events ----------
    $('fillDemoShareTextBtn').addEventListener('click', () => {
      $('rawSharePasteInput').value =
        '通过网盘分享的文件：2027张宇高数18讲重点题型批注版.pdf 链接: https://pan.baidu.com/s/1ZhangYu18Lectures2027 提取码: zy18 --来自百度网盘超级会员V6的分享\n' +
        'https://pan.baidu.com/s/1LegaoPoliticsCore2027?pwd=xz99 腿姐考研政治冲刺背诵手册思维导图.png';
      handleSmartParseTrigger();
    });

    $('runSmartParseBtn').addEventListener('click', handleSmartParseTrigger);
    $('rawSharePasteInput').addEventListener('paste', () => {
      setTimeout(handleSmartParseTrigger, 40);
    });

    $('confirmBatchSaveBtn').addEventListener('click', () => {
      if (!runtime.batchParsedDrafts.length) return;
      const folderId = $('batchTargetFolderSelect').value || '';
      let firstNewId = '';
      runtime.batchParsedDrafts.forEach((draft, idx) => {
        const tInput = document.querySelector(`[data-batch-title="${idx}"]`);
        const pInput = document.querySelector(`[data-batch-pwd="${idx}"]`);
        const tpSel = document.querySelector(`[data-batch-type="${idx}"]`);
        const rType = tpSel ? tpSel.value : draft.resourceType;
        const newMat = {
          id: uid('mat'),
          title: (tInput ? tInput.value.trim() : draft.title) || draft.title,
          shareUrl: draft.shareUrl,
          pwd: pInput ? pInput.value.trim() : draft.pwd,
          resourceType: rType,
          folderId,
          innerPath: '/',
          progress: rType === 'video' ? 'EP01 · 00:00' : 'P.001',
          status: 'todo',
          starred: false,
          tags: [],
          notes: '',
          gallery: [],
          updatedAt: Date.now()
        };
        if (!firstNewId) firstNewId = newMat.id;
        state.materials.unshift(newMat);
      });
      state.isSeedWorkspace = false;
      if (firstNewId) state.ui.selectedMaterialId = firstNewId;
      saveState();
      closeModal('materialModal');
      if (runtime.activeMode === 'matrix') renderMatrixMode();
      else renderStudio();
      toast(`🎉 已批量入库 ${runtime.batchParsedDrafts.length} 份百度网盘资料！`);
    });

    $('saveMaterialBtn').addEventListener('click', () => {
      const title = $('matTitleInput').value.trim();
      if (!title) {
        toast('请填写资料标题');
        $('matTitleInput').focus();
        return;
      }
      const payload = {
        title,
        folderId: $('matFolderSelect').value || '',
        shareUrl: $('matUrlInput').value.trim(),
        pwd: $('matPwdInput').value.trim(),
        resourceType: $('matTypeSelect').value || 'pdf',
        innerPath: $('matInnerPathInput').value.trim(),
        progress: $('matProgressModalInput').value.trim(),
        status: $('matStatusModalSelect').value || 'todo',
        tags: parseTags($('matTagsInput').value),
        updatedAt: Date.now()
      };

      if (runtime.editingMaterialId) {
        const mat = getMaterialById(runtime.editingMaterialId);
        if (mat) Object.assign(mat, payload);
      } else {
        const newMat = Object.assign(
          {
            id: uid('mat'),
            starred: false,
            notes: '',
            gallery: []
          },
          payload
        );
        state.materials.unshift(newMat);
        state.ui.selectedMaterialId = newMat.id;
        state.isSeedWorkspace = false;
      }
      saveState();
      closeModal('materialModal');
      if (runtime.activeMode === 'matrix') renderMatrixMode();
      else renderStudio();
      toast('网盘资料已保存');
    });

    // ---------- Cloze Modal Events ----------
    $('wrapSelectionClozeBtn').addEventListener('click', () => {
      const ta = $('clozeContentInput');
      const s = ta.selectionStart;
      const e = ta.selectionEnd;
      if (s === e) {
        toast('请先在正文中用鼠标选中要挖空的关键词');
        return;
      }
      const chosen = ta.value.slice(s, e);
      ta.value = ta.value.slice(0, s) + `{{${chosen}}}` + ta.value.slice(e);
      ta.focus();
      ta.setSelectionRange(s, e + 4);
    });

    $('autoSuggestClozeBtn').addEventListener('click', () => {
      const ta = $('clozeContentInput');
      let txt = ta.value;
      if (!txt.trim()) return;
      if (/\{\{/.test(txt)) {
        toast('当前已包含 {{挖空}} 标记');
        return;
      }
      // Wrap key segments after colons or inside quotes/brackets
      let count = 0;
      txt = txt.replace(/([：:]\s*)([^。\n；;，,]{2,26})/g, (_, p1, p2) => {
        count++;
        return `${p1}{{${p2.trim()}}}`;
      });
      if (count === 0) {
        txt = txt.replace(/「([^」]{2,20})」|【([^】]{2,20})】/g, (_, a, b) => {
          count++;
          return `{{${a || b}}}`;
        });
      }
      ta.value = txt;
      toast(count > 0 ? `已智能生成 ${count} 处挖空` : '可手动选中核心词点击「选中文字设为 {{挖空}}」');
    });

    $('saveClozeBtn').addEventListener('click', () => {
      const title = $('clozeTitleInput').value.trim();
      const content = $('clozeContentInput').value.trim();
      if (!title || !content) {
        toast('请填写考点标题和正文');
        return;
      }
      const matId = $('clozeSourceMatSelect').value || '';
      const mat = getMaterialById(matId);
      const data = {
        title,
        materialId: matId,
        folderId: mat ? mat.folderId : '',
        anchor: $('clozeAnchorInput').value.trim(),
        tags: parseTags($('clozeTagsInput').value),
        content,
        updatedAt: Date.now()
      };

      if (runtime.editingClozeId) {
        const existing = state.clozeCards.find((c) => c.id === runtime.editingClozeId);
        if (existing) Object.assign(existing, data);
      } else {
        state.clozeCards.unshift(Object.assign({ id: uid('clz'), mastery: 0 }, data));
      }
      saveState();
      closeModal('clozeModal');
      if (runtime.activeMode === 'cloze') renderClozeMode();
      else renderStudio();
      toast('考点挖空卡已保存');
    });

    // ---------- Quiz Single & Batch Modal Events ----------
    $('qTypeSelect').addEventListener('change', syncQuizModalTypeUI);
    $('qStemImgInput').addEventListener('change', async (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      const dataUrl = await fileToDataUrl(file);
      const mId = uid('med');
      await MediaDB.put(mId, dataUrl, file.name);
      runtime.quizModalStemAsset = '';
      runtime.quizModalStemMediaId = mId;
      renderQuizModalStemPreview();
      e.target.value = '';
    });
    $('removeQStemImgBtn').addEventListener('click', () => {
      runtime.quizModalStemAsset = '';
      runtime.quizModalStemMediaId = '';
      renderQuizModalStemPreview();
    });

    $('saveQuizBtn').addEventListener('click', () => {
      const type = $('qTypeSelect').value;
      const stem = $('qStemInput').value.trim();
      if (!stem && !runtime.quizModalStemAsset && !runtime.quizModalStemMediaId) {
        toast('请输入题干文字或上传题干截图');
        return;
      }
      const matId = $('qSourceMatSelect').value || '';
      const mat = getMaterialById(matId);
      const options =
        type === 'subjective'
          ? []
          : $('qOptionsTextarea')
              .value.split(/\r?\n/)
              .map((s) => s.trim())
              .filter(Boolean);
      const rawAns = $('qAnswerInput').value.trim();
      const normAns =
        type === 'subjective'
          ? rawAns
          : rawAns
              .toUpperCase()
              .replace(/[^A-F]/g, '')
              .split('')
              .sort()
              .join('');

      const payload = {
        type,
        materialId: matId,
        folderId: mat ? mat.folderId : '',
        anchor: $('qAnchorInput').value.trim(),
        stem: stem || '（看图作答题）',
        stemImgAsset: runtime.quizModalStemAsset,
        stemImgMediaId: runtime.quizModalStemMediaId,
        options,
        answer: normAns,
        explanation: $('qExplainInput').value.trim(),
        updatedAt: Date.now()
      };

      if (runtime.editingQuizId) {
        const q = state.questions.find((x) => x.id === runtime.editingQuizId);
        if (q) Object.assign(q, payload);
      } else {
        state.questions.unshift(
          Object.assign({ id: uid('q'), isWrong: false, attempts: 0, lastChoice: '' }, payload)
        );
      }
      saveState();
      closeModal('quizModal');
      if (runtime.activeMode === 'quiz') renderQuizMode();
      else renderStudio();
      toast('题目已保存入库');
    });

    $('fillSampleBatchQuizBtn').addEventListener('click', () => {
      $('batchQuizRawInput').value =
        '1. 设 f(x) 在 x=0 处二阶可导，且 lim(x→0) f(x)/x^2 = -1，则 x=0 是 f(x) 的（ ）\n' +
        'A. 极小值点\n' +
        'B. 极大值点\n' +
        'C. 拐点\n' +
        'D. 驻点但非极值点\n' +
        '答案：B\n' +
        '解析：由极限存在且二阶可导知 f(0)=0, f\'(0)=0，利用泰勒展开 f(x) = [f\'\'(0)/2]x^2 + o(x^2)，得 f\'\'(0)/2 = -1 < 0，故 f\'\'(0) = -2 < 0，x=0 为严格极大值点。\n\n' +
        '2. 在 408 操作系统内存管理中，下列属于堆栈类页面置换算法（绝无 Belady 异常）的有（ ）\n' +
        'A. OPT 最佳置换算法\n' +
        'B. FIFO 先进先出算法\n' +
        'C. LRU 最近最久未使用算法\n' +
        'D. 简单 CLOCK 算法\n' +
        '答案：AC\n' +
        '解析：OPT 与 LRU 满足驻留集包含性质（堆栈类），不会出现 Belady 异常；FIFO 会出现 Belady 异常。';
    });

    $('confirmBatchQuizImportBtn').addEventListener('click', () => {
      const raw = $('batchQuizRawInput').value;
      const matId = $('batchQuizMatSelect').value || '';
      const anchor = $('batchQuizAnchorInput').value.trim();
      const items = parseBatchQuestionsText(raw, matId, anchor);
      if (items.length === 0) {
        toast('未解析到有效题目，请按示例格式输入');
        return;
      }
      state.questions = items.concat(state.questions);
      saveState();
      closeModal('batchQuizModal');
      if (runtime.activeMode === 'quiz') renderQuizMode();
      else renderStudio();
      toast(`🎉 成功解析并导入 ${items.length} 道题目！`);
    });

    // ---------- Mode 2 Cloze Controls ----------
    $('clozeViewToggle').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-cview]');
      if (!btn) return;
      runtime.clozeView = btn.dataset.cview;
      renderClozeMode();
    });
    ['clozeFolderFilter', 'clozeMaterialFilter', 'clozeMasteryFilter'].forEach((id) => {
      $(id).addEventListener('change', () => {
        runtime.clozeIdx = 0;
        renderClozeMode();
      });
    });
    $('autoMaskFallbackToggle').addEventListener('change', (e) => {
      runtime.autoMaskFallback = e.target.checked;
      renderClozeMode();
    });

    $('panel-cloze').addEventListener('click', (e) => {
      if (e.target.closest('#fcPrevBtn')) {
        runtime.clozeIdx -= 1;
        renderClozeMode();
      } else if (e.target.closest('#fcNextBtn')) {
        runtime.clozeIdx += 1;
        renderClozeMode();
      } else if (e.target.closest('#fcToggleAllBlanksBtn')) {
        toggleCurrentFlashcardBlanks();
      } else if (e.target.closest('#sheetToggleAllBtn')) {
        runtime.clozeSheetAllRevealed = !runtime.clozeSheetAllRevealed;
        if (!runtime.clozeSheetAllRevealed) runtime.clozeCardRevealedMap = {};
        renderClozeMode();
      }
    });

    // ---------- Mode 3 Quiz Controls ----------
    $('quizViewToggle').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-qview]');
      if (!btn) return;
      runtime.quizView = btn.dataset.qview;
      renderQuizMode();
    });
    $('wrongBookToggleBtn').addEventListener('click', () => {
      runtime.quizOnlyWrong = !runtime.quizOnlyWrong;
      runtime.quizIdx = 0;
      renderQuizMode();
    });
    ['quizFolderFilter', 'quizMaterialFilter', 'quizTypeFilter'].forEach((id) => {
      $(id).addEventListener('change', () => {
        runtime.quizIdx = 0;
        renderQuizMode();
      });
    });
    $('quizStageContainer').addEventListener('click', (e) => {
      if (e.target.closest('#quizPrevBtn')) {
        runtime.quizIdx -= 1;
        renderQuizMode();
      } else if (e.target.closest('#quizNextBtn')) {
        runtime.quizIdx += 1;
        renderQuizMode();
      }
    });

    // ---------- Mode 4 Matrix Controls ----------
    $('matrixFilterInput').addEventListener('input', renderMatrixMode);
    $('matrixFolderFilter').addEventListener('change', renderMatrixMode);
    $('matrixStatusFilter').addEventListener('change', renderMatrixMode);
    $('copyAllLinksBtn').addEventListener('click', () => {
      const list = getFilteredMatrixMaterials();
      if (!list.length) {
        toast('当前无资料可导出');
        return;
      }
      const txt = list
        .map(
          (m, idx) =>
            `${idx + 1}. 【${m.title}】\n   链接：${buildPanAutoPwdUrl(m.shareUrl, m.pwd)}${m.pwd ? `  提取码：${m.pwd}` : ''}\n   路径：${m.innerPath || '/'}  进度：${m.progress || '—'}`
        )
        .join('\n\n');
      copyText(txt, `已复制 ${list.length} 条百度网盘资料清单到剪贴板`);
    });

    // ---------- Global Search Events ----------
    $('globalSearchInput').addEventListener('input', (e) => runGlobalSearch(e.target.value));
    $('globalSearchResults').addEventListener('click', (e) => {
      const item = e.target.closest('[data-cmd-idx]');
      if (!item) return;
      const hit = runtime.searchHits[parseInt(item.dataset.cmdIdx, 10)];
      if (hit && hit.action) hit.action();
    });

    // ---------- Backup & Data Management ----------
    $('exportFullVaultBtn').addEventListener('click', async () => {
      const mediaObj = {};
      mediaCache.forEach((val, key) => {
        mediaObj[key] = val;
      });
      const bundle = {
        _app: '10-pan-vault',
        exportedAt: new Date().toISOString(),
        exam_pan_vault: state,
        media: mediaObj
      };
      const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `云盘研习台完整备份-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(a.href);
      toast('已导出含高清导图快照的完整备份包');
    });

    $('importFullVaultInput').addEventListener('change', async (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      try {
        const text = await file.text();
        const data = JSON.parse(text);
        let nextState = null;
        if (data && data._app === '10-pan-vault' && data.exam_pan_vault) {
          nextState = data.exam_pan_vault;
          if (data.media && typeof data.media === 'object') {
            for (const [k, v] of Object.entries(data.media)) {
              await MediaDB.put(k, v, 'restored');
            }
          }
        } else if (data && typeof data.exam_pan_vault === 'string') {
          // Hub-level backup compatibility!
          nextState = JSON.parse(data.exam_pan_vault);
        } else if (data && Array.isArray(data.materials)) {
          nextState = data;
        }
        if (!nextState || !Array.isArray(nextState.materials)) throw new Error('invalid');
        state = nextState;
        saveState();
        closeModal('backupModal');
        switchMode('studio');
        toast('🎉 备份恢复成功！');
      } catch (_) {
        toast('导入失败：请选择有效的研习台或指挥中心备份 JSON');
      }
      e.target.value = '';
    });

    $('modalClearAllBtn').addEventListener('click', async () => {
      if (!confirm('确定清空全部本地网盘索引、笔记、考点与题目吗？建议先导出备份。')) return;
      await MediaDB.clearAll();
      state = createEmptyWorkspace();
      saveState();
      closeModal('backupModal');
      switchMode('studio');
      toast('已清空全部数据');
    });

    $('modalRestoreSeedBtn').addEventListener('click', async () => {
      if (!confirm('确定恢复内置示例演示空间吗？当前未备份的修改将被覆盖。')) return;
      await MediaDB.clearAll();
      state = window.PAN_VAULT_SEED();
      saveState();
      closeModal('backupModal');
      switchMode('studio');
      toast('已恢复内置考研演示空间');
    });

    // ---------- Lightbox Pan / Zoom / Rotate / Prev / Next ----------
    $('lbCloseBtn').addEventListener('click', () => $('lightboxOverlay').classList.add('hidden'));
    $('lightboxOverlay').addEventListener('click', (e) => {
      if (e.target === $('lightboxStage')) $('lightboxOverlay').classList.add('hidden');
    });
    $('lbZoomInBtn').addEventListener('click', () => {
      runtime.lbScale = Math.min(6, +(runtime.lbScale + 0.3).toFixed(2));
      applyLightboxTransform();
    });
    $('lbZoomOutBtn').addEventListener('click', () => {
      runtime.lbScale = Math.max(0.35, +(runtime.lbScale - 0.25).toFixed(2));
      applyLightboxTransform();
    });
    $('lbResetBtn').addEventListener('click', resetLightboxTransform);
    $('lbRotateBtn').addEventListener('click', () => {
      runtime.lbRot = (runtime.lbRot + 90) % 360;
      applyLightboxTransform();
    });
    $('lbPrevBtn').addEventListener('click', () => {
      if (runtime.lbItems.length <= 1) return;
      runtime.lbIdx = (runtime.lbIdx - 1 + runtime.lbItems.length) % runtime.lbItems.length;
      resetLightboxTransform();
      renderLightboxSlide();
    });
    $('lbNextBtn').addEventListener('click', () => {
      if (runtime.lbItems.length <= 1) return;
      runtime.lbIdx = (runtime.lbIdx + 1) % runtime.lbItems.length;
      resetLightboxTransform();
      renderLightboxSlide();
    });

    const lbStage = $('lightboxStage');
    lbStage.addEventListener(
      'wheel',
      (e) => {
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.15 : 0.87;
        runtime.lbScale = Math.min(6, Math.max(0.35, +(runtime.lbScale * factor).toFixed(3)));
        applyLightboxTransform();
      },
      { passive: false }
    );
    lbStage.addEventListener('pointerdown', (e) => {
      runtime.lbDragging = true;
      runtime.lbStartX = e.clientX - runtime.lbTx;
      runtime.lbStartY = e.clientY - runtime.lbTy;
      lbStage.classList.add('dragging');
      lbStage.setPointerCapture(e.pointerId);
    });
    lbStage.addEventListener('pointermove', (e) => {
      if (!runtime.lbDragging) return;
      runtime.lbTx = e.clientX - runtime.lbStartX;
      runtime.lbTy = e.clientY - runtime.lbStartY;
      applyLightboxTransform();
    });
    lbStage.addEventListener('pointerup', () => {
      runtime.lbDragging = false;
      lbStage.classList.remove('dragging');
    });

    // ---------- Global Keyboard Shortcuts ----------
    document.addEventListener('keydown', (e) => {
      const tag = (e.target && e.target.tagName) || '';
      const inInput = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';

      // Ctrl+K or Cmd+K -> Global Search
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        openGlobalSearch();
        return;
      }

      // Inside Search Modal navigation
      if (!$('searchModal').classList.contains('hidden')) {
        if (e.key === 'Escape') {
          closeModal('searchModal');
          return;
        }
        if (e.key === 'ArrowDown') {
          e.preventDefault();
          if (runtime.searchHits.length) {
            runtime.searchFocusIdx = (runtime.searchFocusIdx + 1) % runtime.searchHits.length;
            renderSearchResults();
          }
          return;
        }
        if (e.key === 'ArrowUp') {
          e.preventDefault();
          if (runtime.searchHits.length) {
            runtime.searchFocusIdx =
              (runtime.searchFocusIdx - 1 + runtime.searchHits.length) % runtime.searchHits.length;
            renderSearchResults();
          }
          return;
        }
        if (e.key === 'Enter' && runtime.searchHits[runtime.searchFocusIdx]) {
          e.preventDefault();
          runtime.searchHits[runtime.searchFocusIdx].action();
          return;
        }
        return;
      }

      // Lightbox shortcuts
      if (!$('lightboxOverlay').classList.contains('hidden')) {
        if (e.key === 'Escape') $('lightboxOverlay').classList.add('hidden');
        if (e.key === 'ArrowLeft') $('lbPrevBtn').click();
        if (e.key === 'ArrowRight') $('lbNextBtn').click();
        return;
      }

      // Escape closes any open modal
      if (e.key === 'Escape') {
        document.querySelectorAll('.modal-backdrop:not(.hidden)').forEach((m) => m.classList.add('hidden'));
        return;
      }

      // Block global workspace shortcuts when typing in inputs or when any modal is open
      if (inInput) return;
      if (document.querySelector('.modal-backdrop:not(.hidden)')) return;

      // `/` opens Global Search
      if (e.key === '/') {
        e.preventDefault();
        openGlobalSearch();
        return;
      }

      // Mode 2 Flashcard shortcuts
      if (runtime.activeMode === 'cloze' && runtime.clozeView === 'card') {
        if (e.code === 'Space') {
          e.preventDefault();
          toggleCurrentFlashcardBlanks();
        } else if (e.key === 'ArrowRight') {
          runtime.clozeIdx += 1;
          renderClozeMode();
        } else if (e.key === 'ArrowLeft') {
          runtime.clozeIdx -= 1;
          renderClozeMode();
        }
      }

      // Mode 3 Single-Question Enter to reveal
      if (runtime.activeMode === 'quiz' && runtime.quizView === 'single' && e.key === 'Enter') {
        const list = getFilteredQuestions();
        const curQ = list[runtime.quizIdx];
        if (curQ && !getQuizSession(curQ.id).revealed) {
          e.preventDefault();
          revealQuestionById(curQ.id);
        }
      }
    });
  }

  function toggleCurrentFlashcardBlanks() {
    const list = getFilteredClozeCards();
    const card = list[runtime.clozeIdx];
    if (!card) return;
    const tokens = tokenizeClozeContent(card.content, runtime.autoMaskFallback);
    const blanks = tokens.filter((t) => t.type === 'blank');
    if (!runtime.clozeCardRevealedMap[card.id]) runtime.clozeCardRevealedMap[card.id] = new Set();
    const set = runtime.clozeCardRevealedMap[card.id];
    if (set.size >= blanks.length) {
      set.clear();
    } else {
      blanks.forEach((b) => set.add(b.index));
    }
    renderClozeMode();
  }

  function revealQuestionById(qId) {
    const q = state.questions.find((x) => x.id === qId);
    if (!q) return;
    const sess = getQuizSession(q.id);
    sess.revealed = true;

    if (q.type === 'single' || q.type === 'multiple') {
      const userChoice = [...sess.selected].sort().join('');
      const normAns = String(q.answer || '')
        .toUpperCase()
        .replace(/[^A-Z]/g, '')
        .split('')
        .sort()
        .join('');
      if (userChoice) {
        q.attempts = (q.attempts || 0) + 1;
        q.lastChoice = userChoice;
        if (userChoice !== normAns) {
          q.isWrong = true;
          toast('回答有误，已自动记入「错题本」以便针对性二刷');
        } else {
          toast('✓ 回答正确！');
        }
        saveState();
      }
    }
    if (runtime.activeMode === 'studio') renderStudio();
    if (runtime.activeMode === 'quiz') renderQuizMode();
  }

  // ---------- Bootstrap & Cross-Device Sync ----------
  async function pullLatestFromServer(forceApply = false) {
    if (!isLocalPythonServer()) return false;
    const hasLocalRaw = !!localStorage.getItem(STORAGE_KEY);
    try {
      const resp = await fetch('/api/workspace-state');
      const data = await resp.json();
      if (data && data.ok && data.hasState && data.state && Array.isArray(data.state.materials)) {
        const localSavedAt = state._savedAt || 0;
        const remoteSavedAt = data.state._savedAt || 0;
        const localMatCnt = (state.materials || []).length;
        const diskMatCnt = data.state.materials.length;
        if (
          forceApply ||
          !hasLocalRaw ||
          state.isSeedWorkspace ||
          remoteSavedAt > localSavedAt + 500 ||
          diskMatCnt > localMatCnt
        ) {
          state = data.state;
          const merged = mergeBuiltinExamPacks(state);
          localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
          if (merged) scheduleDiskSync();
          return true;
        }
      }
      scheduleDiskSync();
    } catch (_) {}
    return false;
  }

  async function tryRestoreFromDiskIfNeeded() {
    await pullLatestFromServer(false);
  }

  function restoreUiCheckpoint() {
    const u = state.ui || {};
    runtime.activeMode = ['studio', 'cloze', 'quiz', 'matrix'].includes(u.activeMode) ? u.activeMode : 'studio';
    runtime.clozeView = u.clozeView === 'sheet' ? 'sheet' : 'card';
    runtime.clozeIdx = Number.isInteger(u.clozeIdx) ? u.clozeIdx : 0;
    runtime.quizView = u.quizView === 'list' ? 'list' : 'single';
    runtime.quizIdx = Number.isInteger(u.quizIdx) ? u.quizIdx : 0;
    runtime.quizOnlyWrong = !!u.quizOnlyWrong;

    (state.questions || []).forEach((q) => {
      if (q.lastChoice) {
        runtime.quizSession[q.id] = {
          selected: new Set(String(q.lastChoice).split('')),
          revealed: true,
          draft: ''
        };
      }
    });

    populateFilterSelects();
    const restoreSelect = (id, val) => {
      const el = $(id);
      if (el && val && [...el.options].some((o) => o.value === val)) el.value = val;
    };
    restoreSelect('clozeFolderFilter', u.clozeFolderFilter);
    restoreSelect('clozeMaterialFilter', u.clozeMaterialFilter);
    restoreSelect('quizFolderFilter', u.quizFolderFilter);
    restoreSelect('quizMaterialFilter', u.quizMaterialFilter);
    restoreSelect('quizTypeFilter', u.quizTypeFilter);
  }

  async function init() {
    await MediaDB.preloadAll();
    await tryRestoreFromDiskIfNeeded();
    bindEvents();
    updateTopBadges();
    restoreUiCheckpoint();
    switchMode(runtime.activeMode);

    document.addEventListener('visibilitychange', async () => {
      if (document.visibilityState === 'visible') {
        const updated = await pullLatestFromServer(false);
        if (updated) {
          updateTopBadges();
          restoreUiCheckpoint();
          switchMode(runtime.activeMode);
          toast('📱 已自动同步其他设备的最新进度');
        }
      }
    });

    window.addEventListener('beforeunload', () => {
      snapshotReadingProgressToUi();
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
      } catch (_) {}
      if (navigator.sendBeacon && isLocalPythonServer()) {
        const blob = new Blob([JSON.stringify(state)], { type: 'application/json' });
        navigator.sendBeacon('/api/workspace-state', blob);
      }
    });
  }

  init();
})();
