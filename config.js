// Zentrale Backend-Adresse. Nutzen index.html, success.html, verfolgen.html
// und dashboard.html gemeinsam. Erkennt automatisch anhand der aktuellen
// Adresse, ob die Seite lokal (localhost/127.0.0.1, z.B. ueber Live Server
// oder dashboard-starten.bat) oder auf Render laeuft, und waehlt die passende
// Backend-Adresse - lokal bleibt alles wie bisher, auf Render wird automatisch
// die echte Backend-URL verwendet. Beim Umzug auf eine eigene Domain oder bei
// einer neuen Render-Backend-Adresse muss nur RENDER_BACKEND_URL unten
// angepasst werden, nicht mehr jede Datei einzeln.
const RENDER_BACKEND_URL = "https://pinocchio-api.onrender.com";
const LOKALE_BACKEND_URL = "http://127.0.0.1:8000";
const _IST_LOKAL = ["localhost", "127.0.0.1"].includes(window.location.hostname);
const BACKEND_URL = _IST_LOKAL ? LOKALE_BACKEND_URL : RENDER_BACKEND_URL;
