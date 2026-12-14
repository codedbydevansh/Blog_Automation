// Runs before the first paint, so the saved theme and sidebar never flash the wrong state.
// A file of its own because the Content-Security-Policy allows no inline scripts.
try {
  const root = document.documentElement;
  const theme = localStorage.getItem('blog-admin-theme');
  if (theme === 'light' || theme === 'dark') root.dataset.theme = theme;
  if (localStorage.getItem('blog-admin-sidebar') === 'collapsed') root.dataset.sidebar = 'collapsed';
} catch { /* storage blocked: follow the system, sidebar open */ }
