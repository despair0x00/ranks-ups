(function () {
  "use strict";

  const DATA_URL = "data/leaderboard.json";
  const THEME_STORAGE_KEY = "rank_ups_theme";
  const AVATAR_COLORS = [
    "#06b6d4",
    "#a855f7",
    "#6366f1",
    "#ec4899",
    "#f97316",
    "#10b981",
    "#3b82f6",
    "#8b5cf6",
  ];

  let leaderboardData = null;
  let allStartups = [];
  let activeView = "all"; // "all" | "movers" | "new"

  const els = {
    appLayout: document.getElementById("app-layout"),
    sidebar: document.getElementById("sidebar"),
    sidebarCollapseBtn: document.getElementById("sidebar-collapse-btn"),
    mobileMenuBtn: document.getElementById("mobile-menu-btn"),
    sidebarTrackedCount: document.getElementById("sidebar-tracked-count"),
    sidebarNicheList: document.getElementById("sidebar-niche-list"),
    resetNicheBtn: document.getElementById("reset-niche-btn"),
    themeLightBtn: document.getElementById("theme-light-btn"),
    themeDarkBtn: document.getElementById("theme-dark-btn"),
    lastUpdated: document.getElementById("last-updated-pill"),
    methodologyBtn: document.getElementById("methodology-btn"),
    moversGrid: document.getElementById("movers-grid"),
    podiumGrid: document.getElementById("podium-grid"),
    disclaimer: document.getElementById("disclaimer-text"),
    quickFilterPills: document.getElementById("quick-filter-pills"),
    searchInput: document.getElementById("search-input"),
    nicheFilter: document.getElementById("niche-filter"),
    sortSelect: document.getElementById("sort-select"),
    rankingsList: document.getElementById("rankings-list"),
    emptyState: document.getElementById("empty-state"),
    resultsCount: document.getElementById("results-count"),
    snapshotCompareLabel: document.getElementById("snapshot-compare-label"),
    // Detail drawer
    detailBackdrop: document.getElementById("detail-backdrop"),
    closeDetailBtn: document.getElementById("close-detail-btn"),
    detailRankBadge: document.getElementById("detail-rank-badge"),
    detailChangeBadge: document.getElementById("detail-change-badge"),
    detailNicheBadge: document.getElementById("detail-niche-badge"),
    detailStatusBadge: document.getElementById("detail-status-badge"),
    detailTitle: document.getElementById("detail-title"),
    detailNotes: document.getElementById("detail-notes"),
    detailTotalScore: document.getElementById("detail-total-score"),
    detailScoreDelta: document.getElementById("detail-score-delta"),
    barTraction: document.getElementById("bar-traction"),
    barMonetization: document.getElementById("bar-monetization"),
    barOutreach: document.getElementById("bar-outreach"),
    valTraction: document.getElementById("val-traction"),
    valMonetization: document.getElementById("val-monetization"),
    valOutreach: document.getElementById("val-outreach"),
    detailChangesList: document.getElementById("detail-changes-list"),
    detailEnrichmentTag: document.getElementById("detail-enrichment-tag"),
    detailOutreachAngle: document.getElementById("detail-outreach-angle"),
    detailBreakdownContainer: document.getElementById("detail-breakdown-container"),
    detailLinksGrid: document.getElementById("detail-links-grid"),
    detailMetaExcerpt: document.getElementById("detail-meta-excerpt"),
    // Methodology modal
    methodologyBackdrop: document.getElementById("methodology-backdrop"),
    closeMethodologyBtn: document.getElementById("close-methodology-btn"),
  };

  // ---------------- Theme ----------------
  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    els.themeLightBtn.classList.toggle("active", theme === "light");
    els.themeDarkBtn.classList.toggle("active", theme === "dark");
    try {
      localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch (_) {
      // Ignore storage errors
    }
  }

  function initTheme() {
    let saved = "dark";
    try {
      const stored = localStorage.getItem(THEME_STORAGE_KEY);
      if (stored === "light" || stored === "dark") saved = stored;
    } catch (_) {
      saved = "dark";
    }
    applyTheme(saved);
    els.themeLightBtn.addEventListener("click", () => applyTheme("light"));
    els.themeDarkBtn.addEventListener("click", () => applyTheme("dark"));
  }

  // ---------------- Helpers ----------------
  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatTimestamp(isoString) {
    if (!isoString) return "Unknown";
    const parsed = new Date(isoString);
    if (Number.isNaN(parsed.getTime())) return isoString;
    return parsed.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function formatDomain(url) {
    try {
      return new URL(url).hostname.replace(/^www\./, "");
    } catch (_) {
      return url;
    }
  }

  function colorForName(name) {
    let hash = 0;
    for (let i = 0; i < name.length; i += 1) {
      hash = (hash * 31 + name.charCodeAt(i)) >>> 0;
    }
    return AVATAR_COLORS[hash % AVATAR_COLORS.length];
  }

  function initialsForName(name) {
    const parts = String(name || "?").trim().split(/[\s.-]+/);
    if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
    return parts[0].slice(0, 2).toUpperCase();
  }

  function countSignals(startup) {
    const sig = startup.signals || {};
    const soc = sig.social_links || {};
    let hits = 0;
    if (sig.has_pricing) hits += 1;
    if (sig.has_careers) hits += 1;
    if (sig.has_blog_or_changelog) hits += 1;
    if (sig.has_enterprise_plan) hits += 1;
    if (sig.has_about_or_contact) hits += 1;
    if (soc.github) hits += 1;
    if (soc.x || soc.linkedin) hits += 1;
    return hits;
  }

  function getRankBadgeClass(rankChange) {
    if (rankChange === "NEW") return "delta-new";
    const num = Number(rankChange);
    if (num > 0) return "delta-up";
    if (num < 0) return "delta-down";
    return "delta-flat";
  }

  function getRankBadgeLabel(rankChange) {
    if (rankChange === "NEW") return "NEW";
    const num = Number(rankChange);
    if (num > 0) return `▲ ${rankChange}`;
    if (num < 0) return `▼ ${rankChange}`;
    return "0";
  }

  function parseRankMoveWeight(rankChange) {
    if (rankChange === "NEW") return 999;
    const num = Number(rankChange);
    return Number.isNaN(num) ? 0 : num;
  }

  // ---------------- Sidebar & Movers ----------------
  function renderSidebarNiches(startups) {
    const counts = new Map();
    startups.forEach((s) => counts.set(s.niche, (counts.get(s.niche) || 0) + 1));
    const current = els.nicheFilter.value;
    const sorted = Array.from(counts.entries()).sort((a, b) => b[1] - a[1]);

    els.sidebarNicheList.innerHTML = sorted
      .map(([niche, count]) => {
        const activeCls = current === niche ? "active" : "";
        return `
          <button type="button" class="niche-side-pill ${activeCls}" data-niche="${escapeHtml(niche)}">
            <span>${escapeHtml(niche)}</span>
            <span class="niche-side-count">${count}</span>
          </button>
        `;
      })
      .join("");

    els.sidebarNicheList.querySelectorAll(".niche-side-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        const chosen = btn.getAttribute("data-niche");
        els.nicheFilter.value = els.nicheFilter.value === chosen ? "all" : chosen;
        renderSidebarNiches(allStartups);
        renderRows();
        els.sidebar.classList.remove("open");
      });
    });
  }

  function populateNicheSelect(startups) {
    const niches = Array.from(new Set(startups.map((s) => s.niche).filter(Boolean))).sort();
    els.nicheFilter.innerHTML = ['<option value="all">All Niches</option>']
      .concat(niches.map((n) => `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`))
      .join("");
  }

  function renderMoversStrip(data) {
    const movers = Array.isArray(data.movers) ? data.movers : [];
    if (movers.length === 0) {
      els.moversGrid.innerHTML = '<span class="mover-chip-note">Baseline week — diffs appear next Monday</span>';
      return;
    }

    els.moversGrid.innerHTML = movers
      .map((m) => {
        const badgeCls = getRankBadgeClass(m.rank_change);
        const badgeLbl = getRankBadgeLabel(m.rank_change);
        return `
          <button type="button" class="mover-chip" data-startup-id="${escapeHtml(m.id)}">
            <span class="delta-badge ${badgeCls}">${escapeHtml(badgeLbl)}</span>
            <span class="mover-chip-name">${escapeHtml(m.name)}</span>
            <span class="mover-chip-note">${escapeHtml(m.highlight)}</span>
          </button>
        `;
      })
      .join("");

    els.moversGrid.querySelectorAll(".mover-chip").forEach((chip) => {
      chip.addEventListener("click", () => openDetailDrawer(chip.getAttribute("data-startup-id")));
    });
  }

  // ---------------- 3D Top-3 Podium ----------------
  function renderPodium(startups) {
    if (startups.length < 3) {
      els.podiumGrid.innerHTML = "";
      return;
    }

    // Order: #2 (left), #1 (center), #3 (right)
    const slots = [
      { item: startups[1], place: 2, cls: "podium-2" },
      { item: startups[0], place: 1, cls: "podium-1" },
      { item: startups[2], place: 3, cls: "podium-3" },
    ];

    els.podiumGrid.innerHTML = slots
      .map(({ item, place, cls }) => {
        const bg = colorForName(item.name);
        const init = initialsForName(item.name);
        const crown = place === 1 ? '<span class="podium-crown" aria-hidden="true">👑</span>' : "";
        return `
          <button type="button" class="podium-slot ${cls}" data-startup-id="${escapeHtml(item.id)}">
            <div class="podium-avatar-wrap">
              ${crown}
              <div class="podium-avatar" style="background:${bg}">${escapeHtml(init)}</div>
            </div>
            <span class="podium-name">${escapeHtml(item.name)}</span>
            <span class="podium-score-pill">${item.score} pts</span>
            <div class="podium-pedestal">
              <div class="pedestal-top"></div>
              <div class="pedestal-face">${place}</div>
            </div>
          </button>
        `;
      })
      .join("");

    els.podiumGrid.querySelectorAll(".podium-slot").forEach((slot) => {
      slot.addEventListener("click", () => openDetailDrawer(slot.getAttribute("data-startup-id")));
    });
  }

  // ---------------- Ranked List Rows ----------------
  function getFilteredAndSorted() {
    const query = els.searchInput.value.trim().toLowerCase();
    const niche = els.nicheFilter.value;
    const sortBy = els.sortSelect.value;

    const filtered = allStartups.filter((item) => {
      if (niche !== "all" && item.niche !== niche) return false;
      if (activeView === "movers" && item.rank_change === "0" && item.score_delta === 0) return false;
      if (activeView === "new" && item.rank_change !== "NEW") return false;
      if (!query) return true;
      const haystack = [item.name, item.niche, item.notes, item.website, ...(item.weekly_changes || [])]
        .join(" ")
        .toLowerCase();
      return haystack.includes(query);
    });

    filtered.sort((a, b) => {
      if (sortBy === "traction") return b.scores.traction - a.scores.traction || b.score - a.score;
      if (sortBy === "monetization") return b.scores.monetization - a.scores.monetization || b.score - a.score;
      if (sortBy === "outreach") return b.scores.outreach - a.scores.outreach || b.score - a.score;
      if (sortBy === "movers") {
        return parseRankMoveWeight(b.rank_change) - parseRankMoveWeight(a.rank_change) || b.score - a.score;
      }
      return a.rank - b.rank;
    });

    return filtered;
  }

  function renderRows() {
    const rows = getFilteredAndSorted();
    els.resultsCount.textContent = `Showing ${rows.length} of ${allStartups.length} startups`;

    if (rows.length === 0) {
      els.rankingsList.innerHTML = "";
      els.emptyState.classList.remove("hidden");
      return;
    }

    els.emptyState.classList.add("hidden");
    els.rankingsList.innerHTML = rows
      .map((item) => {
        const bg = colorForName(item.name);
        const init = initialsForName(item.name);
        const badgeCls = getRankBadgeClass(item.rank_change);
        const badgeLbl = getRankBadgeLabel(item.rank_change);
        const sigHits = countSignals(item);
        const statusHtml =
          item.status && item.status !== "ok"
            ? `<span class="status-badge">${escapeHtml(item.status)}</span>`
            : "";

        const deltaText =
          item.score_delta > 0
            ? `<span class="score-delta-tag" style="color:var(--green)">+${item.score_delta}</span>`
            : item.score_delta < 0
            ? `<span class="score-delta-tag" style="color:var(--red)">${item.score_delta}</span>`
            : "";

        const changeSummary =
          item.weekly_changes && item.weekly_changes.length
            ? item.weekly_changes[0]
            : "";

        return `
          <article class="rank-row" role="listitem" tabindex="0" data-startup-id="${escapeHtml(item.id)}">
            <div class="row-left">
              <span class="rank-circle">${item.rank}</span>
              <div class="row-avatar" style="background:${bg}">${escapeHtml(init)}</div>
              <div class="row-info">
                <div class="row-title-line">
                  <span class="row-name">${escapeHtml(item.name)}</span>
                  <span class="row-niche">${escapeHtml(item.niche)}</span>
                  <span class="delta-badge ${badgeCls}">${escapeHtml(badgeLbl)}</span>
                  ${statusHtml}
                </div>
                <div class="row-subline">
                  <span>Signals: <span class="sig-green">▲ ${sigHits}</span> / 7</span>
                  <span>•</span>
                  <a class="row-domain" href="${escapeHtml(item.website)}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()">${escapeHtml(formatDomain(item.website))}</a>
                  ${changeSummary && !changeSummary.startsWith("No structural") ? `<span>• ${escapeHtml(changeSummary)}</span>` : ""}
                </div>
              </div>
            </div>
            <div class="row-right">
              <span class="score-lbl">Score:</span>
              <strong class="score-val">${item.score} pts</strong>
              ${deltaText}
            </div>
          </article>
        `;
      })
      .join("");

    els.rankingsList.querySelectorAll(".rank-row").forEach((row) => {
      row.addEventListener("click", () => openDetailDrawer(row.getAttribute("data-startup-id")));
      row.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          openDetailDrawer(row.getAttribute("data-startup-id"));
        }
      });
    });
  }

  // ---------------- Detail Drawer & Methodology Modal ----------------
  function renderBreakdownGroup(title, items) {
    if (!items || items.length === 0) {
      return `
        <div class="breakdown-group">
          <h4>${escapeHtml(title)}</h4>
          <p class="breakdown-detail">Itemized breakdown will populate on next live scrape.</p>
        </div>
      `;
    }
    const rowsHtml = items
      .map((item) => {
        const cls = item.earned > 0 ? "pts-pass" : "pts-miss";
        return `
          <div class="breakdown-row">
            <div>
              <strong>${escapeHtml(item.criterion)}</strong>
              <span class="breakdown-detail">${escapeHtml(item.detail)}</span>
            </div>
            <span class="breakdown-pts ${cls}">${item.earned}/${item.max}</span>
          </div>
        `;
      })
      .join("");
    return `<div class="breakdown-group"><h4>${escapeHtml(title)}</h4>${rowsHtml}</div>`;
  }

  function openDetailDrawer(startupId) {
    const item = allStartups.find((s) => s.id === startupId);
    if (!item) return;

    els.detailRankBadge.textContent = `#${item.rank}`;
    els.detailChangeBadge.className = `delta-badge ${getRankBadgeClass(item.rank_change)}`;
    els.detailChangeBadge.textContent = getRankBadgeLabel(item.rank_change);
    els.detailNicheBadge.textContent = item.niche;

    if (item.status && item.status !== "ok") {
      els.detailStatusBadge.textContent = item.status;
      els.detailStatusBadge.classList.remove("hidden");
    } else {
      els.detailStatusBadge.classList.add("hidden");
    }

    els.detailTitle.textContent = item.name;
    els.detailNotes.textContent = item.notes || item.website;
    els.detailTotalScore.textContent = item.score;

    if (item.score_delta > 0) {
      els.detailScoreDelta.textContent = `+${item.score_delta} vs last week`;
      els.detailScoreDelta.style.color = "var(--green)";
    } else if (item.score_delta < 0) {
      els.detailScoreDelta.textContent = `${item.score_delta} vs last week`;
      els.detailScoreDelta.style.color = "var(--red)";
    } else {
      els.detailScoreDelta.textContent = item.rank_change === "NEW" ? "New entry" : "No score change";
      els.detailScoreDelta.style.color = "var(--text-muted)";
    }

    els.barTraction.style.width = `${Math.round((item.scores.traction / 40) * 100)}%`;
    els.barMonetization.style.width = `${Math.round((item.scores.monetization / 35) * 100)}%`;
    els.barOutreach.style.width = `${Math.round((item.scores.outreach / 25) * 100)}%`;
    els.valTraction.textContent = `${item.scores.traction}/40`;
    els.valMonetization.textContent = `${item.scores.monetization}/35`;
    els.valOutreach.textContent = `${item.scores.outreach}/25`;

    const changes = item.weekly_changes && item.weekly_changes.length ? item.weekly_changes : ["No changes recorded"];
    els.detailChangesList.innerHTML = changes.map((c) => `<li>${escapeHtml(c)}</li>`).join("");

    els.detailEnrichmentTag.textContent = item.enrichment_source || "deterministic";
    els.detailOutreachAngle.textContent = item.outreach_angle || "No outreach angle generated.";

    const bd = item.score_breakdown || {};
    els.detailBreakdownContainer.innerHTML = [
      renderBreakdownGroup("Traction & Market Signals (40 pts)", bd.traction),
      renderBreakdownGroup("Monetization Proxy — Public Signal Estimate (35 pts)", bd.monetization),
      renderBreakdownGroup("Outreach Readiness (25 pts)", bd.outreach),
    ].join("");

    const linkCandidates = [
      { label: "Website", url: item.website },
      { label: "Pricing", url: item.signals.pricing_url },
      { label: "Careers", url: item.signals.careers_url },
      { label: "Blog", url: item.signals.blog_url },
      { label: "About / Contact", url: item.signals.about_url },
      { label: "GitHub", url: item.signals.social_links && item.signals.social_links.github },
      { label: "X / Twitter", url: item.signals.social_links && item.signals.social_links.x },
      { label: "LinkedIn", url: item.signals.social_links && item.signals.social_links.linkedin },
      { label: "Community", url: item.signals.social_links && item.signals.social_links.discord_or_community },
    ].filter((entry) => Boolean(entry.url));

    els.detailLinksGrid.innerHTML = linkCandidates
      .map(
        (link) =>
          `<a class="public-link" href="${escapeHtml(link.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(link.label)} ↗</a>`
      )
      .join("");

    const metaParts = [];
    if (item.signals.meta_title) metaParts.push(`<strong>Title:</strong> ${escapeHtml(item.signals.meta_title)}`);
    if (item.signals.h1) metaParts.push(`<strong>H1:</strong> ${escapeHtml(item.signals.h1)}`);
    if (item.signals.meta_description) metaParts.push(`<strong>Description:</strong> ${escapeHtml(item.signals.meta_description)}`);
    if (item.signals.contact_email) metaParts.push(`<strong>Public Email:</strong> ${escapeHtml(item.signals.contact_email)}`);
    els.detailMetaExcerpt.innerHTML = metaParts.length ? metaParts.join("<br>") : "No public metadata excerpt stored.";

    els.detailBackdrop.classList.remove("hidden");
    document.body.style.overflow = "hidden";
  }

  function closeDetailDrawer() {
    els.detailBackdrop.classList.add("hidden");
    document.body.style.overflow = "";
  }

  function openMethodologyModal() {
    els.methodologyBackdrop.classList.remove("hidden");
    document.body.style.overflow = "hidden";
  }

  function closeMethodologyModal() {
    els.methodologyBackdrop.classList.add("hidden");
    document.body.style.overflow = "";
  }

  // ---------------- View Switching & Boot ----------------
  function setActiveView(view) {
    activeView = view;
    els.quickFilterPills.querySelectorAll(".panel-tab").forEach((tab) => {
      tab.classList.toggle("active", tab.getAttribute("data-view") === view);
    });
    document.querySelectorAll(".nav-btn[data-nav]").forEach((btn) => {
      const navKey = btn.getAttribute("data-nav");
      const mapped = navKey === "leaderboard" ? "all" : navKey;
      if (mapped === "all" || mapped === "movers" || mapped === "new") {
        btn.classList.toggle("active", mapped === view);
      }
    });
    renderRows();
  }

  async function loadLeaderboard() {
    try {
      const response = await fetch(DATA_URL, { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      leaderboardData = await response.json();
      allStartups = Array.isArray(leaderboardData.startups) ? leaderboardData.startups : [];

      els.sidebarTrackedCount.textContent = String(allStartups.length);
      els.lastUpdated.textContent = `Last Updated: ${formatTimestamp(leaderboardData.generated_at)}`;
      if (leaderboardData.disclaimer) {
        els.disclaimer.textContent = leaderboardData.disclaimer;
      }
      els.snapshotCompareLabel.textContent = leaderboardData.previous_snapshot_date
        ? `Snapshot ${leaderboardData.snapshot_date} vs. ${leaderboardData.previous_snapshot_date}`
        : `Baseline snapshot: ${leaderboardData.snapshot_date}`;

      populateNicheSelect(allStartups);
      renderSidebarNiches(allStartups);
      renderMoversStrip(leaderboardData);
      renderPodium(allStartups);
      renderRows();
    } catch (error) {
      els.lastUpdated.textContent = "Last Updated: Unavailable";
      els.resultsCount.textContent = "Could not load data/leaderboard.json";
      els.emptyState.classList.remove("hidden");
      els.emptyState.innerHTML =
        "Unable to fetch <code>data/leaderboard.json</code>. Serve <code>site/</code> over HTTP to view live data.";
      console.error("Failed to load leaderboard:", error);
    }
  }

  function bindEvents() {
    els.sidebarCollapseBtn.addEventListener("click", () => {
      els.appLayout.classList.toggle("sidebar-collapsed");
    });

    els.mobileMenuBtn.addEventListener("click", () => {
      els.sidebar.classList.toggle("open");
    });

    els.searchInput.addEventListener("input", renderRows);
    els.nicheFilter.addEventListener("change", () => {
      renderSidebarNiches(allStartups);
      renderRows();
    });
    els.sortSelect.addEventListener("change", renderRows);

    els.resetNicheBtn.addEventListener("click", () => {
      els.nicheFilter.value = "all";
      renderSidebarNiches(allStartups);
      setActiveView("all");
    });

    els.quickFilterPills.querySelectorAll(".panel-tab").forEach((tab) => {
      tab.addEventListener("click", () => setActiveView(tab.getAttribute("data-view")));
    });

    document.querySelectorAll(".nav-btn[data-nav]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nav = btn.getAttribute("data-nav");
        if (nav === "methodology") {
          openMethodologyModal();
        } else if (nav === "leaderboard") {
          setActiveView("all");
        } else if (nav === "movers") {
          setActiveView("movers");
        } else if (nav === "new") {
          setActiveView("new");
        }
        els.sidebar.classList.remove("open");
      });
    });

    els.closeDetailBtn.addEventListener("click", closeDetailDrawer);
    els.detailBackdrop.addEventListener("click", (e) => {
      if (e.target === els.detailBackdrop) closeDetailDrawer();
    });

    els.methodologyBtn.addEventListener("click", openMethodologyModal);
    els.closeMethodologyBtn.addEventListener("click", closeMethodologyModal);
    els.methodologyBackdrop.addEventListener("click", (e) => {
      if (e.target === els.methodologyBackdrop) closeMethodologyModal();
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeDetailDrawer();
        closeMethodologyModal();
        els.sidebar.classList.remove("open");
      }
    });
  }

  initTheme();
  bindEvents();
  loadLeaderboard();
})();
