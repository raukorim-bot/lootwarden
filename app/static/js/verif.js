/* Cookie de sécurité : distingue un navigateur d'un script.
 *
 * Le jeton `sr_verif` (`<secondes>.<signature>`) est demandé au serveur par `POST /verif`, qui le pose
 * lui-même ; ce script ne fait que le demander quand il manque ou a plus d'une semaine (le serveur
 * l'accepte trente jours). Un programme qui lit les pages sans exécuter leur JavaScript ne l'a jamais.
 *
 * Quand le serveur a refusé une action faute de jeton, la page porte `<meta name="sr-verif" content="…">` :
 * le jeton obtenu, on reprend l'action demandée, une seule fois par onglet (jamais de boucle). Si le
 * navigateur refuse le cookie, un message le dit ; le texte vit ici et non dans la page.
 */
(function () {
  'use strict';

  var RENEW_S = 7 * 86400;
  var MARK = 'sr-verif-suite';
  var REFUSED = 'Votre navigateur refuse le cookie de sécurité de ce site (sr_verif), qui sert à écarter les ' +
    'robots (détail en bas de page, « Cookies et données »). Autorisez les cookies de ce site, puis rechargez la page.';

  function issued() {
    var m = document.cookie.match(/(?:^|;\s*)sr_verif=(\d+)\./);
    return m ? parseInt(m[1], 10) : null;
  }

  function announceRefusal() {
    var main = document.querySelector('main .wrap');
    if (!main) return;
    var box = document.createElement('div');
    box.className = 'flash err';
    box.setAttribute('role', 'alert');
    box.setAttribute('data-verif-refus', '');
    box.textContent = REFUSED;
    main.insertBefore(box, main.firstChild);
  }

  var meta = document.querySelector('meta[name="sr-verif"]');
  var since = issued();
  if (!meta && since !== null && Date.now() / 1000 - since < RENEW_S) return;
  if (!window.fetch) return;

  fetch('/verif', { method: 'POST', credentials: 'same-origin', headers: { 'X-Verif': '1' } })
    .then(function (response) {
      if (!meta || !response.ok) return;
      if (issued() === null) {
        announceRefusal();
        return;
      }
      var next = meta.getAttribute('content') || '';
      // Seulement une adresse de ce site, écrite par le serveur.
      if (next.charAt(0) !== '/' || next.charAt(1) === '/') return;
      try {
        if (window.sessionStorage.getItem(MARK) === next) return;
        window.sessionStorage.setItem(MARK, next);
      } catch (error) {
        return;
      }
      location.assign(next);
    })
    .catch(function () {
      /* sans jeton, la page reste celle servie */
    });
})();
