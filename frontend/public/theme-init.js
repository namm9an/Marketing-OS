(function () {
  document.documentElement.setAttribute('data-theme', 'dark');
  document.documentElement.style.colorScheme = 'dark';
  try {
    localStorage.setItem('marketing-os-theme', 'dark');
  } catch {}
})();
