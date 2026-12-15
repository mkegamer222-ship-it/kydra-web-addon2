(() => {
  const manifest = new URL('/manifest.json', window.location.origin).href;
  const input = document.getElementById('manifest-url');
  const button = document.getElementById('copy-button');
  const message = document.getElementById('copy-message');
  const install = document.getElementById('install-link');
  const nuvioInstall = document.getElementById('nuvio-install-link');
  input.value = manifest;
  install.href = `stremio://${window.location.host}/manifest.json`;
  // O esquema nuvio:// sempre aponta para HTTPS; em HTTP, mantém o guia manual.
  if (window.location.protocol === 'https:') {
    nuvioInstall.href = `nuvio://${window.location.host}/manifest.json`;
  }

  button.addEventListener('click', async () => {
    try {
      if (!navigator.clipboard || !window.isSecureContext) throw new Error('Clipboard unavailable');
      await navigator.clipboard.writeText(input.value);
      message.textContent = 'Link copiado! Cole no Stremio ou no Nuvio.';
      button.firstChild.textContent = 'Copiado ';
    } catch (_) {
      input.focus();
      input.select();
      message.textContent = 'Selecione e copie o link manualmente.';
    }
  });
})();
