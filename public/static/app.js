(() => {
  const shell = document.getElementById('appShell');
  const sidebar = document.getElementById('sidebar');
  const backdrop = document.getElementById('sidebarBackdrop');
  const closeSidebar = () => {
    sidebar?.classList.remove('sidebar-open');
    backdrop?.classList.remove('visible');
  };

  document.getElementById('mobileMenu')?.addEventListener('click', () => {
    sidebar?.classList.add('sidebar-open');
    backdrop?.classList.add('visible');
  });
  document.getElementById('sidebarClose')?.addEventListener('click', closeSidebar);
  backdrop?.addEventListener('click', closeSidebar);
  sidebar?.querySelectorAll('a').forEach(link => link.addEventListener('click', closeSidebar));

  const collapseButton = document.getElementById('sidebarCollapse');
  const collapseKey = 'fyyapik-sidebar-collapsed';
  const setCollapsed = collapsed => {
    if (!shell || !collapseButton) return;
    shell.classList.toggle('sidebar-collapsed', collapsed);
    collapseButton.setAttribute('aria-pressed', String(collapsed));
    collapseButton.setAttribute('aria-label', collapsed ? 'Perluas sidebar' : 'Ciutkan sidebar');
    collapseButton.title = collapsed ? 'Perluas sidebar' : 'Ciutkan sidebar';
    collapseButton.innerHTML = `<i class="fa-solid ${collapsed ? 'fa-angles-right' : 'fa-angles-left'}"></i>`;
    try { localStorage.setItem(collapseKey, String(collapsed)); } catch (_) {}
  };
  try {
    if (window.matchMedia('(min-width: 992px)').matches && localStorage.getItem(collapseKey) === 'true') {
      setCollapsed(true);
    }
  } catch (_) {}
  collapseButton?.addEventListener('click', () => setCollapsed(!shell?.classList.contains('sidebar-collapsed')));

  document.querySelectorAll('[data-nav-group]').forEach(button => {
    button.addEventListener('click', () => {
      if (shell?.classList.contains('sidebar-collapsed')) setCollapsed(false);
      const name = button.dataset.navGroup;
      const submenu = document.querySelector(`[data-subnav="${name}"]`);
      const isOpen = button.getAttribute('aria-expanded') === 'true';
      button.setAttribute('aria-expanded', String(!isOpen));
      submenu?.classList.toggle('show', !isOpen);
    });
  });

  const globalSearch = document.getElementById('globalSearch');
  const globalResults = document.getElementById('globalSearchResults');
  const menuEntries = [...document.querySelectorAll('.sidebar-nav a')].map(link => ({
    href: link.getAttribute('href'),
    title: link.textContent.trim(),
    icon: link.querySelector('i')?.className || 'fa-solid fa-arrow-right',
  }));
  const hideGlobalResults = () => globalResults?.classList.remove('show');
  const renderGlobalResults = query => {
    if (!globalResults || !query) { hideGlobalResults(); return; }
    const matches = menuEntries.filter(item => item.title.toLowerCase().includes(query.toLowerCase())).slice(0, 7);
    globalResults.innerHTML = '';
    if (!matches.length) {
      const empty = document.createElement('div');
      empty.className = 'no-results';
      empty.textContent = 'Tidak ada menu yang cocok.';
      globalResults.appendChild(empty);
    } else {
      matches.forEach(item => {
        const link = document.createElement('a');
        link.className = 'global-result';
        link.href = item.href;
        const icon = document.createElement('i');
        icon.className = item.icon;
        const label = document.createElement('span');
        label.textContent = item.title;
        const hint = document.createElement('small');
        hint.textContent = item.href;
        link.append(icon, label, hint);
        link.addEventListener('click', hideGlobalResults);
        globalResults.appendChild(link);
      });
    }
    globalResults.classList.add('show');
  };
  globalSearch?.addEventListener('input', () => renderGlobalResults(globalSearch.value.trim()));
  globalSearch?.addEventListener('focus', () => renderGlobalResults(globalSearch.value.trim()));
  globalSearch?.addEventListener('keydown', event => {
    if (event.key === 'Escape') { globalSearch.value = ''; hideGlobalResults(); globalSearch.blur(); }
    if (event.key === 'Enter') globalResults?.querySelector('a')?.click();
  });
  document.addEventListener('click', event => {
    if (!event.target.closest('.global-search-wrap')) hideGlobalResults();
  });
  document.addEventListener('keydown', event => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
      event.preventDefault(); globalSearch?.focus(); globalSearch?.select();
    }
  });

  const themeButton = document.getElementById('themeToggle');
  const setTheme = dark => {
    document.body.classList.toggle('dark', dark);
    if (themeButton) {
      themeButton.innerHTML = `<i class="fa-regular ${dark ? 'fa-sun' : 'fa-moon'}"></i>`;
      themeButton.setAttribute('aria-label', dark ? 'Aktifkan tema terang' : 'Aktifkan tema gelap');
      themeButton.title = dark ? 'Tema terang' : 'Tema gelap';
    }
    try { localStorage.setItem('fyyapik-theme', dark ? 'dark' : 'light'); } catch (_) {}
  };
  try { setTheme(localStorage.getItem('fyyapik-theme') === 'dark'); } catch (_) { setTheme(false); }
  themeButton?.addEventListener('click', () => setTheme(!document.body.classList.contains('dark')));

  document.getElementById('fullscreenToggle')?.addEventListener('click', async () => {
    try {
      if (!document.fullscreenElement) await document.documentElement.requestFullscreen();
      else await document.exitFullscreen();
    } catch (_) { window.showToast?.('Mode layar penuh tidak tersedia di browser ini.'); }
  });

  const input = document.getElementById('studentSearch');
  const results = document.getElementById('searchResults');
  const studentRecords = window.studentData || [];
  const money = value => 'Rp ' + Number(value || 0).toLocaleString('id-ID');
  const setText = (id, value) => { const el = document.getElementById(id); if (el) el.textContent = value ?? '—'; };
  const fillStudent = student => {
    if (!student) return;
    const emptyState = document.getElementById('emptyState');
    const detail = document.getElementById('studentDetail');
    if (emptyState) emptyState.hidden = true;
    if (detail) detail.hidden = false;
    setText('detailInitial', student.name.split(/\s+/).slice(0, 2).map(part => part[0]).join('').toUpperCase());
    setText('detailName', student.name); setText('detailId', student.id); setText('detailClass', student.class);
    setText('infoId', student.id); setText('infoBirth', student.birth); setText('infoEmail', student.email);
    setText('infoPhone', student.phone); setText('infoAddress', student.address); setText('infoMother', student.mother);
    setText('detailBalance', money(student.balance)); setText('walletId', student.id);
    setText('dailyLimit', money(student.daily_limit)); setText('dailySpent', money(student.daily_spent));
    setText('dailyRemaining', money(Math.max(0, student.daily_limit - student.daily_spent)));
    setText('weeklyLimit', money(student.weekly_limit)); setText('weeklySpent', money(student.weekly_spent));
    setText('weeklyRemaining', money(Math.max(0, student.weekly_limit - student.weekly_spent)));
    const daily = document.getElementById('dailyProgress');
    const weekly = document.getElementById('weeklyProgress');
    if (daily) daily.style.width = `${Math.min(100, (student.daily_spent / Math.max(student.daily_limit, 1)) * 100)}%`;
    if (weekly) weekly.style.width = `${Math.min(100, (student.weekly_spent / Math.max(student.weekly_limit, 1)) * 100)}%`;
    if (input) input.value = student.name;
    document.querySelectorAll('.student-option').forEach(button => button.classList.toggle('chosen', button.dataset.id === student.id));
    hideStudentResults();
  };
  window.selectStudent = id => fillStudent(studentRecords.find(student => student.id === id));
  document.querySelectorAll('.student-option').forEach(button => button.addEventListener('click', () => window.selectStudent(button.dataset.id)));
  function hideStudentResults() { results?.classList.remove('open'); }
  function renderStudentResults(matches) {
    if (!results) return;
    results.replaceChildren();
    if (!matches.length) {
      const empty = document.createElement('div'); empty.className = 'no-results';
      empty.textContent = 'Siswa tidak ditemukan. Coba nama atau nomor induk lain.'; results.appendChild(empty);
    } else {
      matches.forEach(student => {
        const button = document.createElement('button'); button.type = 'button'; button.className = 'result-item';
        const initials = document.createElement('span'); initials.className = 'student-initial'; initials.textContent = student.name.slice(0, 2);
        const copy = document.createElement('span'); const name = document.createElement('b'); name.textContent = student.name;
        const meta = document.createElement('small'); meta.textContent = `${student.id} · ${student.class}`;
        copy.append(name, meta); button.append(initials, copy); button.addEventListener('click', () => fillStudent(student)); results.appendChild(button);
      });
    }
    results.classList.add('open');
  }
  input?.addEventListener('input', () => {
    const query = input.value.trim().toLowerCase();
    if (!query) { hideStudentResults(); return; }
    renderStudentResults(studentRecords.filter(student => student.name.toLowerCase().includes(query) || student.id.toLowerCase().includes(query) || student.class.toLowerCase().includes(query)).slice(0, 8));
  });
  input?.addEventListener('focus', () => { if (input.value.trim()) input.dispatchEvent(new Event('input')); });
  input?.addEventListener('keydown', event => {
    if (event.key === 'Enter') {
      event.preventDefault();
      const query = input.value.trim().toLowerCase();
      const found = studentRecords.find(student => student.name.toLowerCase().includes(query) || student.id.toLowerCase().includes(query) || student.class.toLowerCase().includes(query));
      if (found) fillStudent(found);
    }
    if (event.key === 'Escape') hideStudentResults();
  });
  document.addEventListener('click', event => { if (results && !event.target.closest('.student-search-wrap')) hideStudentResults(); });

  window.showToast = message => {
    let toast = document.querySelector('.toast-message');
    if (!toast) { toast = document.createElement('div'); toast.className = 'toast-message'; document.body.appendChild(toast); }
    toast.textContent = message; toast.classList.add('toast-show');
    clearTimeout(window.toastTimer); window.toastTimer = setTimeout(() => toast.classList.remove('toast-show'), 2600);
  };
})();
