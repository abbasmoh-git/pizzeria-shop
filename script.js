let gesamt = 0;
let warenkorbDaten = {};
let pendingItem = null;

// "lieferung" oder "abholung" - gesteuert über die Radiobuttons im Bestellformular
let bestellart = 'lieferung';

function bestellartGeaendert() {
  bestellart = document.querySelector('input[name="bestellart"]:checked')?.value || 'lieferung';
  const adresseGruppe = document.getElementById('adresse-gruppe');
  const lieferkostenZeile = document.getElementById('lieferkosten-zeile');
  const istAbholung = bestellart === 'abholung';

  if (adresseGruppe) adresseGruppe.style.display = istAbholung ? 'none' : '';
  if (lieferkostenZeile) lieferkostenZeile.style.display = istAbholung ? 'none' : '';

  // Reine Komfortfunktion (siehe checkoutAdressePrefillVersuchen() weiter unten):
  // beim (erneuten) Wechsel zu Lieferung die gespeicherte Standardadresse
  // vorschlagen, sofern das Feld noch leer ist oder nur unseren eigenen letzten
  // Vorschlag enthält - eine zwischenzeitliche manuelle Eingabe bleibt unangetastet.
  if (!istAbholung) checkoutAdressePrefillVersuchen();

  neuRendern();
}

// Die Lieferzone (und damit Lieferkosten/Mindestbestellwert) wird automatisch
// anhand der Adresse bestimmt - der Kunde wählt sie nie selbst aus, und die
// Namen "Olfen"/"erweitert" tauchen an keiner Stelle in der Oberfläche auf.
// Maßgeblich ist am Ende ohnehin die serverseitige Prüfung beim Absenden.
const LIEFERZONEN = {
  olfen:     { kosten: 1.0, mindest: 20.0 },
  erweitert: { kosten: 2.5, mindest: 35.0 },
};

// ===== ONLINE-RABATT + TREUEBONUS - REINE VORSCHAU =====
// Spiegelt main.py (ONLINE_RABATT_PROZENT, TREUE_BONUS_PROZENT, TREUE_ZYKLUS,
// ist_rabattfaehiges_gericht()) für eine korrekte Live-Anzeige im Warenkorb,
// BEVOR die Bestellung abgeschickt wird. Maßgeblich und alleinige Quelle der
// Wahrheit bleibt immer die serverseitige Berechnung in berechne_bestellung() -
// stimmt diese Vorschau je nicht exakt mit der serverseitigen Antwort überein,
// gilt ausschließlich der vom Server zurückgegebene Betrag. Insbesondere die
// Treuebonus-Reservierung (inkl. "nur eine offene Bestellung gleichzeitig")
// kann hier bewusst NUR anhand von treue_bonus_frei aus /auth/login bzw.
// /auth/me angezeigt werden, nicht selbst nachgebildet werden.
const ONLINE_RABATT_PROZENT = 0.10;
const TREUE_BONUS_PROZENT = 0.10;
const TREUE_ZYKLUS = 5;
const NEUKUNDENRABATT_GETRAENKE_NAMEN = new Set([
  "Coca Cola (1,0l)", "Coca Cola light (1,0l)", "Fanta Orange (1,0l)", "Sprite (1,0l)",
  "Mineralwasser (0,75l)", "Vino Bianco (0,75l)", "Vino Rosso (0,75l)", "Vino Rose (0,75l)",
  "Chianti (0,75l)", "Lambrusco (0,75l)",
]);
const NEUKUNDENRABATT_BEILAGEN_NAMEN = new Set(["Butter", "Soße", "Oliven", "Peperoni", "Schafskäse"]);

function rundeCent(x) {
  return Math.round((x + Number.EPSILON) * 100) / 100;
}

// Name bewusst unverändert gelassen (identisch zu main.py) - dieselbe Regel
// entscheidet jetzt sowohl, was NICHT zum rabattfähigen Warenwert zählt
// (aktuell ungenutzt, da der Online-Rabatt den vollen Warenwert erfasst), als
// auch, ob ein Artikel als "echtes Gericht" für die Treuebonus-Qualifikation zählt.
function istRabattfaehigesGericht(name) {
  if (name === "Lieferkosten") return false;
  if (name.startsWith("Extra")) return false;
  if (NEUKUNDENRABATT_GETRAENKE_NAMEN.has(name)) return false;
  if (NEUKUNDENRABATT_BEILAGEN_NAMEN.has(name)) return false;
  return true;
}

// Baut dieselbe pro-Einheit-Artikelliste, die auch beim Absenden an
// /bestellen bzw. /checkout-session geschickt wird (siehe dort) - einmal
// definiert und an beiden Stellen verwendet, damit Vorschau und tatsächlich
// gesendete Daten niemals auseinanderlaufen können.
function baueArtikelVorschauListe() {
  let liste = [];
  Object.values(warenkorbDaten).forEach(item => {
    for (let i = 0; i < item.menge; i++) {
      liste.push({ name: item.name, preis: item.preis });
      (item.extras || []).forEach(e => {
        liste.push({ name: e.key, preis: e.preis });
      });
    }
  });
  return liste;
}

// Aktualisiert die "Online-Rabatt (−10%)"- und "Treuebonus (−10%)"-Zeilen im
// Warenkorb sowie den Fortschrittshinweis ("Noch 1 Bestellung... "). Gibt den
// aktuell angezeigten GESAMT-Rabattbetrag (online + ggf. Bonus) zurück, damit
// aktualisierelieferkosten() ihn von der Gesamtsumme abziehen kann.
function aktualisiereRabattVorschau() {
  const onlineZeile = document.getElementById('onlineRabattZeile');
  const onlineBetragEl = document.getElementById('onlineRabattBetragAnzeige');
  const treueZeile = document.getElementById('treueBonusZeile');
  const treueBetragEl = document.getElementById('treueBonusBetragAnzeige');
  const hinweis = document.getElementById('treueHinweis');

  const eingeloggt = !!aktuellerKunde;
  const artikelListe = baueArtikelVorschauListe();
  const warenwert = rundeCent(artikelListe.reduce((s, a) => s + a.preis, 0));
  const enthaeltGericht = artikelListe.some(a => istRabattfaehigesGericht(a.name));

  let onlineBetrag = 0;
  let treueBetrag = 0;
  if (eingeloggt && warenwert > 0) {
    onlineBetrag = rundeCent(warenwert * ONLINE_RABATT_PROZENT);
    // treue_bonus_frei (aus /auth/login bzw. /auth/me) heißt: der Kunde steht
    // bei 4/5 (o.ä.) UND der Bonus-Slot ist gerade nicht durch eine andere
    // offene Bestellung reserviert - exakt die Voraussetzung, unter der die
    // KOMMENDE Bestellung serverseitig den Bonus bekäme.
    if (enthaeltGericht && aktuellerKunde.treue_bonus_frei) {
      treueBetrag = rundeCent(warenwert * TREUE_BONUS_PROZENT);
    }
  }

  if (onlineZeile) onlineZeile.style.display = onlineBetrag > 0 ? 'flex' : 'none';
  if (onlineBetragEl) onlineBetragEl.textContent = onlineBetrag.toFixed(2).replace('.', ',');
  if (treueZeile) treueZeile.style.display = treueBetrag > 0 ? 'flex' : 'none';
  if (treueBetragEl) treueBetragEl.textContent = treueBetrag.toFixed(2).replace('.', ',');

  // Der Fortschrittshinweis wird nur gezeigt, wenn der Kunde kurz vor dem
  // Bonus steht (treue_bonus_frei), aber der Warenkorb ihn gerade NICHT schon
  // auslöst (noch kein Gericht drin, oder Warenkorb leer) - sobald die
  // Bonus-Zeile selbst sichtbar ist, wäre der Hinweistext nur eine Doppelung.
  if (hinweis) {
    hinweis.style.display = (eingeloggt && aktuellerKunde.treue_bonus_frei && treueBetrag === 0) ? '' : 'none';
  }

  return rundeCent(onlineBetrag + treueBetrag);
}

// ===== ADRESSE AUTOCOMPLETE & LIEFERGEBIET ERKENNUNG =====
const RESTAURANT_LAT = 51.7089;
const RESTAURANT_LON = 7.3753;
const MAX_LIEFERRADIUS_KM = 7.5;

let adresseGeoResult = null; // { lat, lon, gebiet: 'innerorts'|'ausserorts'|null }
let adresseDebounceTimer = null;

function haversineKm(lat1, lon1, lat2, lon2) {
  const R = 6371;
  const dLat = (lat2 - lat1) * Math.PI / 180;
  const dLon = (lon2 - lon1) * Math.PI / 180;
  const a = Math.sin(dLat / 2) ** 2
    + Math.cos(lat1 * Math.PI / 180) * Math.cos(lat2 * Math.PI / 180) * Math.sin(dLon / 2) ** 2;
  return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

function adresseEingabe() {
  clearTimeout(adresseDebounceTimer);
  adresseGeoResult = null;
  const q = document.getElementById('adresse').value.trim();
  if (q.length < 3) {
    document.getElementById('adresse-vorschlaege').style.display = 'none';
    document.getElementById('lieferstatus').style.display = 'none';
    aktualisierelieferkosten();
    return;
  }
  adresseDebounceTimer = setTimeout(() => ladeVorschlaege(q), 420);
}

async function ladeVorschlaege(query) {
  const url = `https://nominatim.openstreetmap.org/search?format=json&q=${encodeURIComponent(query)}&countrycodes=de&limit=5&addressdetails=1`;
  try {
    const res = await fetch(url, { headers: { 'Accept-Language': 'de' } });
    const data = await res.json();
    zeigeVorschlaege(data);
  } catch (e) {
    console.error('Nominatim Fehler:', e);
  }
}

function zeigeVorschlaege(results) {
  const box = document.getElementById('adresse-vorschlaege');
  if (!results || results.length === 0) {
    box.style.display = 'none';
    return;
  }
  box._results = results;
  box.innerHTML = results.map((r, i) => {
    const dist = haversineKm(RESTAURANT_LAT, RESTAURANT_LON, parseFloat(r.lat), parseFloat(r.lon));
    const inRange = dist <= MAX_LIEFERRADIUS_KM;
    const distText = dist < 1 ? `${Math.round(dist * 1000)} m` : `${dist.toFixed(1)} km`;
    const addr = r.address || {};
    const hauptzeile = [
      addr.road && addr.house_number ? `${addr.road} ${addr.house_number}` : (addr.road || r.name || ''),
    ].filter(Boolean).join('');
    const nebenzeile = [
      addr.postcode,
      addr.city || addr.town || addr.village || addr.municipality || ''
    ].filter(Boolean).join(' ');
    return `<div class="adresse-vorschlag${inRange ? '' : ' av-ausserhalb'}" onclick="waehleAdresse(${i})">
      <span class="av-main">${hauptzeile || r.display_name.split(',')[0]}</span>
      <span class="av-sub">${nebenzeile}</span>
      <span class="av-dist">${distText}</span>
    </div>`;
  }).join('');
  box.style.display = 'block';
}

// Wertet ein einzelnes Nominatim-Ergebnis aus: bestimmt Entfernung/Liefergebiet
// und setzt adresseGeoResult sowie die #lieferstatus-Anzeige entsprechend.
// Gemeinsam verwendet von waehleAdresse() (manuelle Auswahl aus der
// Vorschlagsliste) und checkoutAdresseAutoValidieren() weiter unten
// (automatische Validierung der vorausgefüllten Standardadresse) - damit
// Liefergebiet, Lieferkosten und Mindestbestellwert in beiden Fällen
// garantiert über exakt dieselbe Logik bestimmt werden, ohne Duplikation.
// Verändert absichtlich NICHT den Text von #adresse - das bleibt Sache der
// jeweiligen Aufrufer.
function geoErgebnisAuswerten(r) {
  const addr = r.address || {};
  const ort = addr.city || addr.town || addr.village || addr.municipality || '';
  const lat = parseFloat(r.lat);
  const lon = parseFloat(r.lon);
  const dist = haversineKm(RESTAURANT_LAT, RESTAURANT_LON, lat, lon);
  const statusEl = document.getElementById('lieferstatus');

  if (dist > MAX_LIEFERRADIUS_KM) {
    adresseGeoResult = { lat, lon, gebiet: null };
    statusEl.className = 'lieferstatus status-ausserhalb';
    statusEl.innerHTML = `<i data-feather="alert-circle"></i><span>Leider außerhalb unseres Liefergebiets (${dist.toFixed(1)} km · max. ${MAX_LIEFERRADIUS_KM} km Luftlinie)</span>`;
  } else {
    // Zone wird nur intern bestimmt (für Lieferkosten/Mindestbestellwert) -
    // dem Kunden wird nie "Innerorts"/"Außerorts" o.ä. angezeigt.
    const isOlfen = ort.toLowerCase().includes('olfen') || (addr.postcode || '') === '59399';
    const gebiet = isOlfen ? 'olfen' : 'erweitert';
    adresseGeoResult = { lat, lon, gebiet };
    const { kosten, mindest } = LIEFERZONEN[gebiet];
    statusEl.className = 'lieferstatus status-innerorts';
    statusEl.innerHTML = `<i data-feather="check-circle"></i><span>Lieferung möglich · Lieferkosten: ${kosten.toFixed(2).replace('.', ',')} € · Mindestbestellwert: ${mindest.toFixed(2).replace('.', ',')} €</span>`;
  }
  statusEl.style.display = 'flex';
  if (window.feather) feather.replace({ width: 16, height: 16, 'stroke-width': 2 });
  aktualisierelieferkosten();
}

function waehleAdresse(idx) {
  const box = document.getElementById('adresse-vorschlaege');
  const r = box._results && box._results[idx];
  if (!r) return;

  const input = document.getElementById('adresse');
  const addr = r.address || {};
  const strasseMitNr = addr.road
    ? (addr.house_number ? `${addr.road} ${addr.house_number}` : addr.road)
    : '';
  const ort = addr.city || addr.town || addr.village || addr.municipality || '';
  const teile = [strasseMitNr, addr.postcode, ort].filter(Boolean);
  input.value = teile.length > 0 ? teile.join(', ') : r.display_name;

  box.style.display = 'none';

  geoErgebnisAuswerten(r);
}

// Vorschläge schließen bei Klick außerhalb
document.addEventListener('click', function (e) {
  const box = document.getElementById('adresse-vorschlaege');
  const input = document.getElementById('adresse');
  if (box && input && !box.contains(e.target) && e.target !== input) {
    box.style.display = 'none';
  }
});

// Zeigt eine Live-Schätzung der Lieferkosten, sobald die Adresse aus den
// Vorschlägen ausgewählt wurde. Vor der Auswahl (oder bei erfundenen/nicht
// bestätigten Adressen) wird noch nichts behauptet - maßgeblich ist ohnehin
// die serverseitige Prüfung beim Absenden der Bestellung.
function aktualisierelieferkosten() {
  const gesamtEl = document.getElementById('summe-gesamt');
  const anzeige = document.getElementById('lieferkosten-anzeige');

  // rabattBetrag zuerst ermitteln (aktualisiert dabei auch die Rabatt-Zeile und
  // den Berechtigungshinweis) - Lieferkosten selbst werden NIE rabattiert,
  // siehe berechne_bestellung() in main.py.
  const rabattBetrag = aktualisiereRabattVorschau();

  if (bestellart === 'abholung') {
    if (gesamtEl) gesamtEl.textContent = rundeCent(gesamt - rabattBetrag).toFixed(2).replace('.', ',');
    return;
  }

  if (adresseGeoResult && adresseGeoResult.gebiet) {
    const { kosten } = LIEFERZONEN[adresseGeoResult.gebiet];
    if (anzeige) anzeige.textContent = kosten.toFixed(2).replace('.', ',') + ' €';
    if (gesamtEl) gesamtEl.textContent = rundeCent(gesamt + kosten - rabattBetrag).toFixed(2).replace('.', ',');
  } else {
    if (anzeige) anzeige.textContent = 'wird anhand der Adresse berechnet';
    if (gesamtEl) gesamtEl.textContent = rundeCent(gesamt - rabattBetrag).toFixed(2).replace('.', ',');
  }
}

// ===== EXTRAS KONFIGURATION =====
const TIERISCHE_EXTRAS = new Set([
  'Dönerfleisch','Garnelen','Gorgonzola','Hähnchenbrust','Lachs',
  'Meeresfrüchte','Mozzarella','Muscheln','Scampi'
]);

const PASTA_EXTRAS_SET = new Set(['Gorgonzola','Mozzarella','Schafskäse','Extra Käse']);

// Preis-Tier-Konfiguration
const TIER_PREISE = {
  klein:   { tierisch: 2.0, normal: 1.0, key: 'Extra [Klein]: ',   noBroetchen: true },
  normal:  { tierisch: 2.5, normal: 1.5, key: 'Extra: ',           noBroetchen: false },
  maxi:    { tierisch: 3.5, normal: 2.0, key: 'Extra [Maxi]: ',    noBroetchen: false },
  pasta:   { tierisch: 2.5, normal: 1.5, key: 'Extra: ',           noBroetchen: true, onlyPasta: true },
  familie: { tierisch: 3.5, normal: 2.0, key: 'Extra [Familie]: ', noBroetchen: false },
  party:   { tierisch: 4.5, normal: 3.0, key: 'Extra [Party]: ',   noBroetchen: false },
};

function toggleMenu() {
  let nav = document.getElementById("navMobile");
  nav.classList.toggle("open");
}

// Erkennt Tier/Kategorie anhand von Artikelname + Akkordeon-Kontext
function erkenneKategorie(name, btn) {
  const nameLower = name.toLowerCase();
  const akkordeon = btn ? btn.closest('.akkordeon') : null;
  const kopfText = akkordeon ? (akkordeon.querySelector('.akkordeon-kopf')?.textContent || '').toLowerCase() : '';

  if (kopfText.includes('getränk') || kopfText.includes('dessert')) return 'getränk';
  if (kopfText.includes('salat') && !kopfText.includes('famili') && !kopfText.includes('party')) return 'salat';
  if (kopfText.includes('vorspeise') || kopfText.includes('beilagen')) return 'keine';
  if (kopfText.includes('grill')) return 'begrenzt';
  if (kopfText.includes('spaghetti') || kopfText.includes('rigatoni') || kopfText.includes('tagliatelle')) return 'pasta';
  if (nameLower.includes('nudelplatte')) return 'pasta';
  if (nameLower.includes('salatplatte')) return 'salat';
  if (nameLower.includes('familienpizza')) return 'familie';
  if (nameLower.includes('partypizza')) return 'party';

  if (nameLower.includes('(maxi)')) return 'maxi';
  if (nameLower.includes('(klein)')) return 'klein';
  if (kopfText.includes('taschen')) return 'klein';
  if (nameLower.includes('gefüllt')) return 'klein';

  return 'normal';
}

// Aktualisiert Preise + Sichtbarkeit in extrasSektion-voll je nach Tier
function aktualisiereExtrasModal(tier) {
  const sektion = document.getElementById('extrasSektion-voll');
  if (!sektion) return;
  const config = TIER_PREISE[tier];
  if (!config) return;

  sektion.querySelectorAll('input[type=checkbox]').forEach(cb => {
    const extraName = cb.value;
    const container = cb.closest('.pb-wrapper') || cb.closest('label.extra-item');
    if (!container) return;

    let sichtbar = true;
    if (config.onlyPasta && !PASTA_EXTRAS_SET.has(extraName)) sichtbar = false;
    if (config.noBroetchen && extraName === 'Pizzabrötchen') sichtbar = false;

    container.style.display = sichtbar ? '' : 'none';
    if (!sichtbar) { cb.checked = false; return; }

    const isTierisch = TIERISCHE_EXTRAS.has(extraName);
    const newPreis = isTierisch ? config.tierisch : config.normal;
    cb.dataset.preis = newPreis.toFixed(2);

    const label = cb.closest('label.extra-item');
    if (label) {
      const span = label.querySelector('span');
      if (span) span.textContent = `+${newPreis.toFixed(2).replace('.', ',')} €`;
    }
  });
}

// Zeigt eine Modal-Sektion, blendet die anderen aus
function zeigeSektion(sektionId) {
  document.querySelectorAll('.extras-sektion').forEach(s => s.classList.remove('aktiv'));
  const el = document.getElementById(sektionId);
  if (el) el.classList.add('aktiv');
}

// Toggle für Pizzabrötchen-Unterauswahl
function togglePbAuswahl(auswahlId, checkbox) {
  const el = document.getElementById(auswahlId);
  if (!el) return;
  el.classList.toggle('sichtbar', checkbox.checked);
}

// Toggle für Extra-Dressing-Auswahl
function toggleDressingExtra(checkbox) {
  const el = document.getElementById('extraDressingAuswahl');
  if (!el) return;
  el.classList.toggle('sichtbar', checkbox.checked);
}

function bestellen(name, preis, btn) {
  // Ungefülltes Pizzabrötchen → nur Soße/Butter-Auswahl
  if (name === 'Pizzabrötchen') {
    pendingItem = { name, preis, btn, kategorie: 'brötchen' };
    const modal = document.getElementById("extrasModal");
    const erstesBrötchen = modal.querySelector('input[name="brötchenSauce"]');
    if (erstesBrötchen) erstesBrötchen.checked = true;
    document.getElementById("modalSub").textContent = "Auswahl für";
    document.getElementById("modalGerichtName").textContent = name;
    zeigeSektion('extrasSektion-brötchen');
    modal.classList.add("aktiv");
    return;
  }

  const kategorie = erkenneKategorie(name, btn);

  if (kategorie === 'getränk' || kategorie === 'keine') {
    bestellenDirekt(name, preis, btn);
    return;
  }

  pendingItem = { name, preis, btn, kategorie };

  const modal = document.getElementById("extrasModal");
  // Reset aller Inputs
  modal.querySelectorAll("input[type=checkbox]").forEach(cb => { cb.checked = false; });
  modal.querySelectorAll(".pb-auswahl").forEach(el => el.classList.remove('sichtbar'));
  const ersterDressing = modal.querySelector('input[name="dressing"]');
  if (ersterDressing) ersterDressing.checked = true;
  modal.querySelectorAll('input[name^="pbSauce"]').forEach((r, i) => { r.checked = (i % 2 === 0); });
  const ersteBeilage = modal.querySelector('input[name="beilage"]');
  if (ersteBeilage) ersteBeilage.checked = true;
  const ersterExtraDressingTyp = modal.querySelector('input[name="extraDressingTyp"]');
  if (ersterExtraDressingTyp) ersterExtraDressingTyp.checked = true;

  // Passende Sektion anzeigen
  if (kategorie === 'salat') {
    document.getElementById("modalSub").textContent = "Extras hinzufügen für";
    zeigeSektion('extrasSektion-dressing');
    // Zusätzlich volle Extras mit Normal-Preisen anzeigen
    document.getElementById('extrasSektion-voll').classList.add('aktiv');
    aktualisiereExtrasModal('normal');
  } else if (kategorie === 'begrenzt') {
    document.getElementById("modalSub").textContent = "Extras hinzufügen für";
    zeigeSektion('extrasSektion-begrenzt');
  } else {
    // klein, normal, maxi, pasta → volle Extraliste mit tier-spezifischen Preisen
    document.getElementById("modalSub").textContent = "Extras hinzufügen für";
    zeigeSektion('extrasSektion-voll');
    aktualisiereExtrasModal(kategorie);
  }

  document.getElementById("modalGerichtName").textContent = name;
  modal.classList.add("aktiv");
}

function bestellenDirekt(name, preis, btn) {
  if (warenkorbDaten[name]) {
    warenkorbDaten[name].menge += 1;
  } else {
    warenkorbDaten[name] = { name, preis, menge: 1 };
  }
  neuRendern();
  blinkBtn(btn);
}

function extrasBestaetigen() {
  if (!pendingItem) return;

  const { name, preis, btn, kategorie } = pendingItem;
  const modal = document.getElementById("extrasModal");

  // === Pizzabrötchen: Sauce in Artikelname aufnehmen ===
  if (kategorie === 'brötchen') {
    const sauceRadio = modal.querySelector('input[name="brötchenSauce"]:checked');
    const sauce = sauceRadio ? sauceRadio.value : 'Soße';
    const fullName = `${name} mit ${sauce}`;
    if (warenkorbDaten[fullName]) { warenkorbDaten[fullName].menge += 1; }
    else { warenkorbDaten[fullName] = { name: fullName, preis, menge: 1 }; }
    neuRendern();
    blinkBtn(btn);
    modal.classList.remove("aktiv");
    pendingItem = null;
    return;
  }

  // Hauptartikel anlegen oder menge erhöhen
  if (!warenkorbDaten[name]) {
    warenkorbDaten[name] = { name, preis, menge: 1, extras: [] };
  } else {
    warenkorbDaten[name].menge += 1;
  }
  const eintrag = warenkorbDaten[name];

  // === Salat: Dressing + Extras ===
  if (kategorie === 'salat') {
    const dressingRadio = modal.querySelector('input[name="dressing"]:checked');
    const dressing = dressingRadio ? dressingRadio.value : 'Joghurt';
    eintrag.note = `Dressing: ${dressing}`;

    // Extra Dressing
    const extraDressingCheck = modal.querySelector('#extraDressingCheck');
    if (extraDressingCheck && extraDressingCheck.checked) {
      const typRadio = modal.querySelector('input[name="extraDressingTyp"]:checked');
      const typ = typRadio ? typRadio.value : 'Joghurt';
      eintrag.extras.push({ key: `Extra: Extra Dressing ${typ}`, label: `Extra Dressing (${typ})`, preis: 0.5 });
    }
    // Normale Extras mit Normal-Preisen
    const tierKey = TIER_PREISE['normal'].key;
    document.getElementById('extrasSektion-voll').querySelectorAll('input[type=checkbox]:checked').forEach(cb => {
      eintrag.extras.push({ key: `${tierKey}${cb.value}`, label: cb.value, preis: parseFloat(cb.dataset.preis) });
    });

  } else if (kategorie === 'begrenzt') {
    // Beilage als Note
    const beilageRadio = modal.querySelector('input[name="beilage"]:checked');
    if (beilageRadio && beilageRadio.value) {
      eintrag.note = beilageRadio.value;
    }
    // Mayo / Ketchup
    document.getElementById('extrasSektion-begrenzt').querySelectorAll('input[type=checkbox]:checked').forEach(cb => {
      eintrag.extras.push({ key: `Extra: ${cb.value}`, label: cb.value, preis: parseFloat(cb.dataset.preis) });
    });

  } else {
    // Alle anderen: volle Extras mit Tier-Preisen
    const tierConfig = TIER_PREISE[kategorie];
    const tierKey = tierConfig ? tierConfig.key : 'Extra: ';
    document.getElementById('extrasSektion-voll').querySelectorAll('input[type=checkbox]:checked').forEach(cb => {
      eintrag.extras.push({ key: `${tierKey}${cb.value}`, label: cb.value, preis: parseFloat(cb.dataset.preis) });
    });
  }

  neuRendern();
  blinkBtn(btn);
  modal.classList.remove("aktiv");
  pendingItem = null;
}

function schliesseExtras(event) {
  if (!event || event.target === document.getElementById("extrasModal") || event.currentTarget.classList.contains("modal-schliessen")) {
    document.getElementById("extrasModal").classList.remove("aktiv");
    pendingItem = null;
  }
}

function blinkBtn(btn) {
  if (!btn) return;
  btn.classList.add("hinzugefuegt");
  const originalHTML = btn.innerHTML;
  btn.innerHTML = btn.innerHTML.replace(/[\d,]+ €/, "✓");
  setTimeout(() => {
    btn.innerHTML = originalHTML;
    btn.classList.remove("hinzugefuegt");
  }, 800);
}

async function abschicken() {
  let name = document.getElementById("name").value.trim();
  let telefon = document.getElementById("telefon").value.trim();
  let email = document.getElementById("email").value.trim();
  let adresse = document.getElementById("adresse").value.trim();
  let hinweis = document.getElementById("hinweis").value.trim();
  let zahlung = document.querySelector('input[name="zahlung"]:checked')?.value || 'bar';
  let button = document.getElementById("bestellButton");
  let buttonText = document.getElementById("buttonText");
  let buttonSpinner = document.getElementById("buttonSpinner");

  const istAbholung = bestellart === 'abholung';
  const EMAIL_MUSTER = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

  if (name === "" || telefon === "" || email === "" || (!istAbholung && adresse === "")) {
    zeigeMeldung(istAbholung
      ? "Bitte Name, Telefonnummer und E-Mail-Adresse eingeben!"
      : "Bitte Name, Telefonnummer, E-Mail-Adresse und Adresse eingeben!", "error");
    return;
  }

  if (!EMAIL_MUSTER.test(email)) {
    zeigeMeldung("Bitte gib eine gültige E-Mail-Adresse ein.", "error");
    return;
  }

  if (Object.keys(warenkorbDaten).length === 0) {
    zeigeMeldung("Bitte zuerst etwas bestellen!", "error");
    return;
  }

  // Dieselbe Funktion, die auch für die Live-Vorschau der Zwischensumme/des
  // Online-Rabatts/Treuebonus verwendet wird (siehe baueArtikelVorschauListe
  // weiter oben) - Vorschau und tatsächlich gesendete Daten sind damit garantiert
  // identisch aufgebaut.
  let artikelListe = baueArtikelVorschauListe();

  let bestellungsDaten;

  if (istAbholung) {
    // Abholung: keine Adresse, kein Liefergebiet, keine Lieferkosten/Mindestbestellwert
    bestellungsDaten = {
      name, telefon, email, adresse: "", hinweis,
      artikel: artikelListe,
      gesamt: gesamt,
      zahlung: zahlung,
      bestellart: 'abholung',
    };
  } else {
    // Die Adresse muss aus den Vorschlägen ausgewählt worden sein - eine frei
    // getippte, nicht bestätigte Adresse (z. B. eine erfundene Adresse) wird
    // hier abgelehnt. Der Server prüft die Adresse beim Absenden ohnehin noch
    // einmal unabhängig, das hier ist nur die schnelle Rückmeldung im Formular.
    if (!adresseGeoResult || !adresseGeoResult.gebiet) {
      zeigeMeldung("Bitte wähle deine Adresse aus der Vorschlagsliste aus, damit wir sie prüfen können.", "error");
      return;
    }

    const { mindest } = LIEFERZONEN[adresseGeoResult.gebiet];

    if (gesamt < mindest) {
      zeigeMeldung(`Mindestbestellwert für deine Adresse: ${mindest.toFixed(2).replace('.', ',')} €`, "error");
      return;
    }

    // Die Lieferkosten werden serverseitig anhand der Adresse berechnet und
    // als eigener Posten ergänzt - hier wird nur die Artikelsumme geschickt.
    bestellungsDaten = {
      name, telefon, email, adresse, hinweis,
      artikel: artikelListe,
      gesamt: gesamt,
      zahlung: zahlung,
      bestellart: 'lieferung',
    };
  }

  button.disabled = true;
  buttonSpinner.style.display = "inline-block";

  // === Online-Zahlung (PayPal / Kreditkarte) ===
  if (zahlung === 'paypal' || zahlung === 'kreditkarte') {
    buttonText.textContent = "Weiterleitung zur Zahlung...";
    try {
      let response = await fetch(`${BACKEND_URL}/checkout-session`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify(bestellungsDaten)
      });
      // /checkout-session verlangt seit Schritt 5 eine gültige Kundensession. Statt
      // eines rohen 401-Fehlers öffnen wir die Konto-Oberfläche mit einer
      // verständlichen Erklärung - der Warenkorb bleibt dabei unverändert erhalten,
      // weil kein Seitenwechsel stattfindet.
      if (response.status === 401) {
        button.disabled = false;
        buttonText.textContent = "Bestellung abschicken";
        buttonSpinner.style.display = "none";
        oeffneKontoModal('login', 'bestellen');
        return;
      }
      let data = await response.json();
      if (data.url) {
        window.location.href = data.url;  // → zu Stripe weiterleiten
      } else {
        zeigeMeldung(data.message || "Fehler beim Erstellen der Zahlung.", "error");
        button.disabled = false;
        buttonText.textContent = "Bestellung abschicken";
        buttonSpinner.style.display = "none";
      }
    } catch (error) {
      zeigeMeldung("Backend nicht erreichbar oder Serverfehler.", "error");
      console.error(error);
      button.disabled = false;
      buttonText.textContent = "Bestellung abschicken";
      buttonSpinner.style.display = "none";
    }
    return;
  }

  // === Barzahlung ===
  buttonText.textContent = "Wird gesendet...";
  await new Promise(resolve => setTimeout(resolve, 2000));

  try {
    let response = await fetch(`${BACKEND_URL}/bestellen`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "include",
      body: JSON.stringify(bestellungsDaten)
    });

    // /bestellen verlangt seit Schritt 5 eine gültige Kundensession. Statt eines
    // rohen 401-Fehlers öffnen wir die Konto-Oberfläche mit einer verständlichen
    // Erklärung - der Warenkorb bleibt dabei unverändert erhalten, weil kein
    // Seitenwechsel stattfindet. Der finally-Block weiter unten setzt den Button
    // ohnehin zurück.
    if (response.status === 401) {
      oeffneKontoModal('login', 'bestellen');
      return;
    }

    let data = await response.json();

    if (data.status === "ok") {
      warenkorbDaten = {};
      neuRendern();
      document.getElementById("name").value = "";
      document.getElementById("telefon").value = "";
      document.getElementById("email").value = "";
      document.getElementById("adresse").value = "";
      document.getElementById("hinweis").value = "";
      // Weiter zur Tracking-Seite, damit der Kunde den Status verfolgen kann
      window.location.href = data.tracking_url || "verfolgen.html";
    } else {
      zeigeMeldung(data.message || "Fehler bei der Bestellung.", "error");
    }
  } catch (error) {
    zeigeMeldung("Backend nicht erreichbar oder Serverfehler.", "error");
    console.error(error);
  } finally {
    button.disabled = false;
    buttonText.textContent = "Bestellung abschicken";
    buttonSpinner.style.display = "none";
  }
}

function neuRendern() {
  const warenkorb = document.getElementById("warenkorb");
  warenkorb.innerHTML = "";
  gesamt = 0;

  if (Object.keys(warenkorbDaten).length === 0) {
    const leer = document.createElement("li");
    leer.className = "warenkorb-leer";
    leer.textContent = "Noch nichts im Warenkorb.";
    warenkorb.appendChild(leer);
    document.getElementById("summe").textContent = "0,00";
    document.getElementById("summe-gesamt").textContent = "0,00";
    return;
  }

  Object.values(warenkorbDaten).forEach((item) => {
    const extras = item.extras || [];
    const extrasPreis = extras.reduce((s, e) => s + e.preis, 0);
    const zeilenPreis = (item.preis + extrasPreis) * item.menge;
    gesamt += zeilenPreis;

    const anzeigeName = item.displayName || item.name;

    // Extras als HTML-Liste
    const extrasHtml = extras.map((e, idx) => `
      <div class="warenkorb-extra">
        <span>+ ${e.label} &nbsp;(${e.preis.toFixed(2).replace('.', ',')} €)</span>
        <button class="extra-entfernen" onclick="extraEntfernen('${item.name}', ${idx})" title="Entfernen">×</button>
      </div>`).join('');

    const li = document.createElement("li");
    li.innerHTML = `
      <div class="warenkorb-links">
        <div class="warenkorb-name">${anzeigeName} × ${item.menge} &nbsp;— ${zeilenPreis.toFixed(2).replace('.', ',')} €</div>
        ${item.note ? `<div class="warenkorb-note">${item.note}</div>` : ''}
        ${extrasHtml}
      </div>
      <div class="mengen-buttons">
        <button class="menge-btn" onclick="minus('${item.name}')">−</button>
        <span class="menge-zahl">${item.menge}</span>
        <button class="menge-btn" onclick="plus('${item.name}')">+</button>
      </div>`;
    warenkorb.appendChild(li);
  });

  document.getElementById("summe").textContent = gesamt.toFixed(2).replace('.', ',');
  aktualisierelieferkosten();
}

function plus(name) {
  warenkorbDaten[name].menge += 1;
  neuRendern();
}

function minus(name) {
  warenkorbDaten[name].menge -= 1;
  if (warenkorbDaten[name].menge <= 0) delete warenkorbDaten[name];
  neuRendern();
}

function extraEntfernen(itemName, idx) {
  if (warenkorbDaten[itemName]) {
    warenkorbDaten[itemName].extras.splice(idx, 1);
    neuRendern();
  }
}
function zeigeMeldung(text, typ = "ok") {
  let box = document.getElementById("meldung");

  box.textContent = text;
  box.style.display = "block";

  if (typ === "error") {
    box.classList.add("fehler");
  } else {
    box.classList.remove("fehler");
  }

  setTimeout(() => {
    box.style.display = "none";
  }, 3000);
}
function toggleAkkordeon(kopf) {
  const inhalt = kopf.nextElementSibling;
  kopf.classList.toggle('offen');
  inhalt.classList.toggle('offen');
}

// ===== SPEISE-SUCHE =====
function speiseSuchen(query) {
  const clearBtn = document.getElementById('speiseSucheClear');
  const keinErgebnis = document.getElementById('sucheKeinErgebnis');
  const q = query.trim().toLowerCase();

  clearBtn.style.display = q ? 'block' : 'none';

  // Alle Akkordeons holen
  const akkordeons = document.querySelectorAll('.akkordeon');
  let irgendwasGefunden = false;

  if (!q) {
    // Suche leer: alles zurücksetzen
    akkordeons.forEach(ak => {
      ak.style.display = '';
      ak.querySelectorAll('.menu-zeile').forEach(z => z.style.display = '');
      ak.querySelectorAll('.pasta-sub-titel').forEach(t => t.style.display = '');
      // Akkordeon wieder schließen
      ak.removeAttribute('open');
    });
    keinErgebnis.style.display = 'none';
    return;
  }

  akkordeons.forEach(ak => {
    const zeilen = ak.querySelectorAll('.menu-zeile');
    let treffer = 0;

    zeilen.forEach(zeile => {
      const h3 = zeile.querySelector('h3');
      const p  = zeile.querySelector('p');
      const text = ((h3 ? h3.textContent : '') + ' ' + (p ? p.textContent : '')).toLowerCase();
      if (text.includes(q)) {
        zeile.style.display = '';
        treffer++;
      } else {
        zeile.style.display = 'none';
      }
    });

    if (treffer > 0) {
      ak.style.display = '';
      ak.setAttribute('open', '');  // Akkordeon aufklappen
      // Sub-Titel: zeige nur die, bei denen danach noch sichtbare Zeilen kommen
      const subTitel = ak.querySelectorAll('.pasta-sub-titel');
      subTitel.forEach(titel => {
        // Nächstes menu-liste nach diesem Titel
        let sibling = titel.nextElementSibling;
        let hatSichtbareZeile = false;
        while (sibling && !sibling.classList.contains('pasta-sub-titel')) {
          if (sibling.classList.contains('menu-liste')) {
            sibling.querySelectorAll('.menu-zeile').forEach(z => {
              if (z.style.display !== 'none') hatSichtbareZeile = true;
            });
          }
          sibling = sibling.nextElementSibling;
        }
        titel.style.display = hatSichtbareZeile ? '' : 'none';
      });
      irgendwasGefunden = true;
    } else {
      ak.style.display = 'none';
    }
  });

  keinErgebnis.style.display = irgendwasGefunden ? 'none' : 'block';
}

function speiseSucheLeeren() {
  const input = document.getElementById('speiseSuche');
  input.value = '';
  speiseSuchen('');
  input.focus();
}


// ===== DIASHOW =====
let diashowAktiv = 0;
const diashowAnzahl = 6;
let diashowTimer;

function diashowZeige(index) {
  const slides = document.querySelectorAll('.diashow-slide');
  const dots = document.querySelectorAll('.diashow-dot');
  slides.forEach(s => s.classList.remove('active', 'leaving'));
  dots.forEach(d => d.classList.remove('active'));
  diashowAktiv = (index + diashowAnzahl) % diashowAnzahl;
  slides[diashowAktiv].classList.add('active');
  if (dots[diashowAktiv]) dots[diashowAktiv].classList.add('active');
}

function diashowVor(richtung) {
  clearInterval(diashowTimer);
  diashowZeige(diashowAktiv + richtung);
  diashowAutoplay();
}

function diashowAutoplay() {
  diashowTimer = setInterval(() => diashowZeige(diashowAktiv + 1), 4000);
}

function diashowInit() {
  const container = document.getElementById('diashowDots');
  if (!container) return;
  for (let i = 0; i < diashowAnzahl; i++) {
    const dot = document.createElement('button');
    dot.className = 'diashow-dot' + (i === 0 ? ' active' : '');
    dot.onclick = () => { clearInterval(diashowTimer); diashowZeige(i); diashowAutoplay(); };
    container.appendChild(dot);
  }
  diashowAutoplay();
}

document.addEventListener('DOMContentLoaded', diashowInit);

// ===== ÖFFNUNGSZEITEN =====
// Die Öffnungszeiten kommen ausschließlich vom Backend (einzige Quelle der
// Wahrheit, siehe main.py). Hier wird nur angezeigt/gesperrt, nie erneut
// festgelegt - die eigentliche Prüfung passiert beim Absenden serverseitig.
async function pruefeOeffnungszeiten() {
  try {
    const res = await fetch(`${BACKEND_URL}/oeffnungszeiten`);
    const daten = await res.json();
    aktualisiereOeffnungsstatus(daten.geoeffnet, daten.text);
  } catch (e) {
    console.error('Öffnungszeiten konnten nicht geladen werden:', e);
  }
}

function aktualisiereOeffnungsstatus(geoeffnet, text) {
  let banner = document.getElementById('geschlossen-banner');
  const button = document.getElementById('bestellButton');

  if (!geoeffnet) {
    if (!banner) {
      banner = document.createElement('div');
      banner.id = 'geschlossen-banner';
      banner.className = 'geschlossen-banner';
      document.body.prepend(banner);
    }
    banner.textContent = text;
    if (button) {
      button.disabled = true;
      button.title = text;
    }
  } else {
    if (banner) banner.remove();
    if (button) {
      button.disabled = false;
      button.title = '';
    }
  }
}

document.addEventListener('DOMContentLoaded', pruefeOeffnungszeiten);
// Regelmäßig erneut prüfen, falls die Seite über eine Öffnungs-/Schließzeit
// hinweg geöffnet bleibt.
setInterval(pruefeOeffnungszeiten, 5 * 60 * 1000);

// ===== KUNDENKONTO (Schritt 6) =====
// aktuellerKunde ist ausschließlich eine Anzeige-Kopie dessen, was /auth/me bzw.
// /auth/login zurückgeben - die eigentliche Identitätsprüfung passiert bei jeder
// Bestellung weiterhin serverseitig über das HttpOnly-Session-Cookie
// (pruefe_kunden_login in main.py), niemals über diesen JS-Zustand.
let aktuellerKunde = null;
let kontoModalGrund = null;       // null | 'bestellen' - steuert den Hinweistext im Modal
let letzteRegistrierteEmail = ""; // für den Resend-Button in der Bestätigungsbox
let kontoResendSperreBis = 0;     // rein clientseitige 60s-Anzeige, spiegelt nur die
                                  // ohnehin serverseitige Sperre (RESEND_VERIFIKATION_SPERRE)

function oeffneKontoModal(tab, grund) {
  kontoModalGrund = grund || null;
  const hinweis = document.getElementById('kontoModalHinweis');
  hinweis.style.display = (grund === 'bestellen') ? 'block' : 'none';
  wechsleKontoTab(tab || 'login');
  document.getElementById('kontoModal').classList.add('aktiv');
}

function schliesseKontoModal(event) {
  if (!event || event.target === document.getElementById("kontoModal")) {
    document.getElementById("kontoModal").classList.remove("aktiv");
  }
}

function wechsleKontoTab(tab) {
  const loginForm = document.getElementById('kontoLoginForm');
  const registerForm = document.getElementById('kontoRegisterForm');
  const bestaetigung = document.getElementById('kontoRegBestaetigung');
  const tabs = document.getElementById('kontoTabs');
  const tabLogin = document.getElementById('kontoTabLogin');
  const tabRegister = document.getElementById('kontoTabRegister');
  const titel = document.getElementById('kontoModalTitel');

  bestaetigung.style.display = 'none';
  tabs.style.display = 'flex';
  document.getElementById('kontoLoginFehler').style.display = 'none';
  document.getElementById('kontoRegFehler').style.display = 'none';
  document.getElementById('kontoLoginResendZeile').style.display = 'none';

  if (tab === 'register') {
    loginForm.style.display = 'none';
    registerForm.style.display = 'block';
    tabLogin.classList.remove('aktiv');
    tabRegister.classList.add('aktiv');
    titel.textContent = 'Registrieren';
  } else {
    loginForm.style.display = 'block';
    registerForm.style.display = 'none';
    tabRegister.classList.remove('aktiv');
    tabLogin.classList.add('aktiv');
    titel.textContent = 'Anmelden';
  }
}

async function kontoRegistrierenSenden(event) {
  event.preventDefault();
  const vorname = document.getElementById('kontoRegVorname').value.trim();
  const nachname = document.getElementById('kontoRegNachname').value.trim();
  const email = document.getElementById('kontoRegEmail').value.trim();
  const passwort = document.getElementById('kontoRegPasswort').value;
  const passwortWiederholen = document.getElementById('kontoRegPasswortWiederholen').value;
  const fehlerBox = document.getElementById('kontoRegFehler');
  const button = document.getElementById('kontoRegButton');
  const buttonText = document.getElementById('kontoRegButtonText');
  const spinner = document.getElementById('kontoRegSpinner');

  fehlerBox.style.display = 'none';

  if (passwort !== passwortWiederholen) {
    fehlerBox.textContent = 'Die Passwörter stimmen nicht überein.';
    fehlerBox.style.display = 'block';
    return;
  }

  button.disabled = true;
  spinner.style.display = 'inline-block';
  buttonText.textContent = 'Wird gesendet...';

  try {
    const res = await fetch(`${BACKEND_URL}/auth/register`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'include',
      body: JSON.stringify({ vorname, nachname, email, passwort }),
    });
    const data = await res.json();

    if (res.ok) {
      letzteRegistrierteEmail = email;
      document.getElementById('kontoRegisterForm').style.display = 'none';
      document.getElementById('kontoTabs').style.display = 'none';
      document.getElementById('kontoModalHinweis').style.display = 'none';
      document.getElementById('kontoModalTitel').textContent = 'Fast geschafft!';
      document.getElementById('kontoRegResendStatus').style.display = 'none';
      document.getElementById('kontoRegBestaetigung').style.display = 'block';
    } else {
      fehlerBox.textContent = data.detail || 'Registrierung fehlgeschlagen.';
      fehlerBox.style.display = 'block';
    }
  } catch (e) {
    fehlerBox.textContent = 'Backend nicht erreichbar. Bitte später erneut versuchen.';
    fehlerBox.style.display = 'block';
    console.error(e);
  } finally {
    button.disabled = false;
    buttonText.textContent = 'Registrieren';
    spinner.style.display = 'none';
  }
}

async function kontoLoginSenden(event) {
  event.preventDefault();
  const email = document.getElementById('kontoLoginEmail').value.trim();
  const passwort = document.getElementById('kontoLoginPasswort').value;
  const fehlerBox = document.getElementById('kontoLoginFehler');
  const resendZeile = document.getElementById('kontoLoginResendZeile');
  const button = document.getElementById('kontoLoginButton');
  const buttonText = document.getElementById('kontoLoginButtonText');
  const spinner = document.getElementById('kontoLoginSpinner');

  fehlerBox.style.display = 'none';
  resendZeile.style.display = 'none';
  button.disabled = true;
  spinner.style.display = 'inline-block';
  buttonText.textContent = 'Wird geprüft...';

  const warBestellVersuch = kontoModalGrund === 'bestellen';

  try {
    const res = await fetch(`${BACKEND_URL}/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'include',
      body: JSON.stringify({ email, passwort }),
    });
    const data = await res.json();

    if (res.ok) {
      document.getElementById('kontoLoginPasswort').value = '';
      schliesseKontoModal();
      setKontoStatus(data);
      zeigeMeldung(warBestellVersuch
        ? 'Angemeldet! Du kannst deine Bestellung jetzt abschicken.'
        : `Willkommen zurück, ${data.vorname}!`);
      kontoModalGrund = null;
    } else {
      fehlerBox.textContent = data.detail || 'Anmeldung fehlgeschlagen.';
      fehlerBox.style.display = 'block';
      // 403 bedeutet hier immer "E-Mail noch nicht bestätigt" (main.py auth_login) -
      // an dieser Stelle war das Passwort bereits korrekt, daher verrät der
      // Resend-Vorschlag nichts zusätzlich über fremde Konten.
      if (res.status === 403) {
        resendZeile.style.display = 'block';
      }
    }
  } catch (e) {
    fehlerBox.textContent = 'Backend nicht erreichbar. Bitte später erneut versuchen.';
    fehlerBox.style.display = 'block';
    console.error(e);
  } finally {
    button.disabled = false;
    buttonText.textContent = 'Anmelden';
    spinner.style.display = 'none';
  }
}

async function kontoResendSenden(email) {
  email = (email || '').trim();
  if (!email) return;
  if (Date.now() < kontoResendSperreBis) return; // clientseitig bereits gesperrt

  const buttons = [document.getElementById('kontoLoginResendBtn'), document.getElementById('kontoRegResendBtn')]
    .filter(Boolean);
  const statusBox = document.getElementById('kontoRegResendStatus');

  buttons.forEach(b => b.disabled = true);

  try {
    await fetch(`${BACKEND_URL}/auth/resend-verification`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'include',
      body: JSON.stringify({ email }),
    });
  } catch (e) {
    console.error(e);
  }

  // Die Antwort von /auth/resend-verification ist bewusst IMMER dieselbe neutrale
  // Meldung (siehe main.py) - unabhängig davon, ob wirklich eine neue Mail
  // verschickt oder die Anfrage serverseitig stillschweigend gedrosselt wurde. Wir
  // zeigen deshalb ebenfalls immer dieselbe Bestätigung und sperren den Button hier
  // nur clientseitig für 60s (passend zur serverseitigen RESEND_VERIFIKATION_SPERRE),
  // damit niemand den Button spammen kann.
  const neutraleMeldung = 'Falls ein noch nicht bestätigtes Konto mit dieser E-Mail-Adresse existiert, wurde soeben eine neue Bestätigungs-E-Mail verschickt.';
  if (statusBox) {
    statusBox.textContent = neutraleMeldung;
    statusBox.style.display = 'block';
  }
  zeigeMeldung(neutraleMeldung);

  kontoResendSperreBis = Date.now() + 60000;
  kontoResendCountdown(buttons);
}

function kontoResendCountdown(buttons) {
  const restSekunden = Math.ceil((kontoResendSperreBis - Date.now()) / 1000);
  if (restSekunden <= 0) {
    buttons.forEach(b => { b.disabled = false; b.textContent = 'Bestätigungs-E-Mail erneut senden'; });
    return;
  }
  buttons.forEach(b => { b.textContent = `Erneut senden (${restSekunden}s)`; });
  setTimeout(() => kontoResendCountdown(buttons), 1000);
}

function setKontoStatus(kunde) {
  const vorherigeKundeId = aktuellerKunde ? aktuellerKunde.kunde_id : null;
  aktuellerKunde = kunde || null;

  // Wechselt der eingeloggte Kunde (oder wird abgemeldet), dürfen zwischenzeitlich
  // geladene Bestellungen/Adressen eines ANDEREN Kunden niemals im Konto-App-Cache
  // hängen bleiben - sonst könnte im selben Browser kurzzeitig der falsche Kunde
  // seine Daten sehen, falls die Konto-App direkt danach erneut geöffnet wird.
  if (!aktuellerKunde || aktuellerKunde.kunde_id !== vorherigeKundeId) {
    kontoAppCacheZuruecksetzen();
  }

  const aus = document.getElementById('nav-konto-aus');
  const an = document.getElementById('nav-konto-an');
  const ausMobil = document.getElementById('nav-konto-aus-mobil');
  const anMobil = document.getElementById('nav-konto-an-mobil');

  if (aktuellerKunde) {
    aus.style.display = 'none';
    an.style.display = '';
    ausMobil.style.display = 'none';
    anMobil.style.display = '';
    document.getElementById('nav-konto-vorname').textContent = aktuellerKunde.vorname;
    document.getElementById('nav-konto-vorname-mobil').textContent = aktuellerKunde.vorname;

    // Bestellformular komfortabel vorbefüllen, sofern noch leer. Das ist reiner
    // Komfort - der Server überschreibt Name/E-Mail bei jeder Bestellung ohnehin
    // ausschließlich mit den echten Kontodaten (siehe main.py /bestellen,
    // /checkout-session), unabhängig davon, was hier im Formular steht.
    const nameFeld = document.getElementById('name');
    const emailFeld = document.getElementById('email');
    if (nameFeld && !nameFeld.value.trim()) nameFeld.value = `${aktuellerKunde.vorname} ${aktuellerKunde.nachname}`;
    if (emailFeld && !emailFeld.value.trim()) emailFeld.value = aktuellerKunde.email;

    // Dieselbe Komfort-Vorbefüllung wie oben, jetzt für die gespeicherte
    // Standard-Lieferadresse (siehe checkoutAdressePrefillVersuchen() weiter
    // unten) - greift beim Login UND beim automatischen Wiederherstellen einer
    // bestehenden Session nach einem Seiten-Reload.
    checkoutAdressePrefillVersuchen();
  } else {
    aus.style.display = '';
    an.style.display = 'none';
    ausMobil.style.display = '';
    anMobil.style.display = 'none';
  }

  // Online-Rabatt/Treuebonus-Hinweis/-Zeilen hängen vom Login-Status ab (siehe
  // aktualisiereRabattVorschau) - bei jedem Login/Logout/Seitenladen neu
  // berechnen, auch wenn der Warenkorb selbst unverändert ist.
  aktualisierelieferkosten();
}

// Beim Laden der Seite prüfen, ob bereits eine gültige Session-Cookie besteht
// (z.B. nach einem Reload), damit der Kunde automatisch als eingeloggt erkannt wird.
async function ladeKontoStatus() {
  try {
    const res = await fetch(`${BACKEND_URL}/auth/me`, { credentials: 'include' });
    if (res.ok) {
      setKontoStatus(await res.json());
    } else {
      setKontoStatus(null);
    }
  } catch (e) {
    console.error('Konto-Status konnte nicht geladen werden:', e);
    setKontoStatus(null);
  }
}

async function kontoAbmelden() {
  try {
    await fetch(`${BACKEND_URL}/auth/logout`, { method: 'POST', credentials: 'include' });
  } catch (e) {
    console.error(e);
  }
  setKontoStatus(null);
  schliesseKontoPanel();
  zeigeMeldung('Abgemeldet.');
}

function oeffneKontoPanel() {
  document.getElementById('kontoPanelModal').classList.add('aktiv');
  kontoAppWechsleTab(kontoAppAktuellerTab || 'uebersicht');
}

function schliesseKontoPanel(event) {
  if (!event || event.target === document.getElementById("kontoPanelModal")) {
    document.getElementById("kontoPanelModal").classList.remove("aktiv");
  }
}

// ===== KUNDENKONTO-APP: ausgebauter Kontobereich =====
// Übersicht / Meine Bestellungen / Treue & Rabatte / Persönliche Daten /
// Lieferadressen / Sicherheit / Einstellungen.
//
// Grundprinzip (wie beim Rest des Kundenkontos): hier wird NICHTS an Rabatt-
// oder Treuelogik nachgebaut. Die einzigen Datenquellen sind /auth/me (schon
// vorhanden, liefert treue_zaehler/treue_bonus_frei), /konto/bestellungen und
// /konto/adressen. Dieses Modul zeigt diese Serverdaten nur an.

let kontoAppAktuellerTab = 'uebersicht';
let kontoBestellungenCache = null; // Array oder null (noch nicht geladen)
let kontoAdressenCache = null;     // Array oder null (noch nicht geladen)

function kontoAppCacheZuruecksetzen() {
  kontoBestellungenCache = null;
  kontoAdressenCache = null;
}

const KONTO_STATUS_LABEL = {
  eingegangen: 'Eingegangen',
  bestaetigt: 'Bestätigt',
  fertig: 'Fertig',
};
function kontoStatusLabel(status) {
  return KONTO_STATUS_LABEL[status] || status;
}
function kontoStatusBadgeKlasse(status) {
  return `konto-status-badge konto-status-${status in KONTO_STATUS_LABEL ? status : 'eingegangen'}`;
}

function kontoFormatGeld(betrag) {
  return (Number(betrag) || 0).toFixed(2).replace('.', ',') + ' €';
}

function kontoFormatDatum(isoString) {
  try {
    const d = new Date(isoString);
    return d.toLocaleDateString('de-DE', { day: '2-digit', month: '2-digit', year: 'numeric' })
      + ' · ' + d.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' });
  } catch (e) {
    return isoString;
  }
}

// Kurze, für Menschen lesbare Bestellnummer (die order_id ist intern ein langer
// Hex-String) - wir zeigen die ersten 8 Zeichen in Großschreibung, konsistent
// mit success.html/verfolgen.html, die dieselbe order_id ebenfalls verkürzt
// anzeigen.
function kontoBestellnummerKurz(orderId) {
  return (orderId || '').slice(0, 8).toUpperCase();
}

function kontoAppWechsleTab(tab) {
  kontoAppAktuellerTab = tab;

  document.querySelectorAll('.konto-app-nav-item[data-tab]').forEach(btn => {
    btn.classList.toggle('aktiv', btn.dataset.tab === tab);
  });
  document.querySelectorAll('.konto-tab-panel').forEach(panel => {
    panel.classList.toggle('aktiv', panel.id === `kontoTab-${tab}`);
  });

  if (tab === 'uebersicht') kontoAppRenderUebersicht();
  else if (tab === 'bestellungen') kontoAppLadeBestellungen();
  else if (tab === 'treue') kontoAppRenderTreue();
  else if (tab === 'persoenlich') kontoAppRenderPersoenlich();
  else if (tab === 'adressen') kontoAppLadeAdressen();
  else if (tab === 'sicherheit') { /* reine Formulare, keine Daten zu laden */ }
  else if (tab === 'einstellungen') { /* reine Formulare, keine Daten zu laden */ }

  if (window.feather) feather.replace();
}

// --- 1. Übersicht ---
function kontoAppRenderUebersicht() {
  if (!aktuellerKunde) return;
  document.getElementById('kontoUebersichtBegruessung').textContent = `Hallo ${aktuellerKunde.vorname}!`;
  kontoRenderTreueBlock(
    document.getElementById('kontoUebersichtTreueZahl'),
    document.getElementById('kontoUebersichtProgressBar'),
    document.getElementById('kontoUebersichtTreueHinweis'),
  );
  kontoAppLadeBestellungen(true);
}

function kontoRenderTreueBlock(zahlEl, barEl, hinweisEl) {
  const stand = aktuellerKunde.treue_zaehler % TREUE_ZYKLUS;
  zahlEl.textContent = `${stand} / ${TREUE_ZYKLUS}`;
  barEl.style.width = `${(stand / TREUE_ZYKLUS) * 100}%`;

  if (aktuellerKunde.treue_bonus_frei) {
    hinweisEl.textContent = 'Dein zusätzlicher 10-%-Treuebonus ist bereit und wird automatisch bei deiner nächsten Bestellung angewendet.';
  } else {
    const fehlend = TREUE_ZYKLUS - stand;
    hinweisEl.textContent = `Noch ${fehlend} ${fehlend === 1 ? 'qualifizierende Bestellung' : 'qualifizierende Bestellungen'} bis zu deinem zusätzlichen 10-%-Treuebonus.`;
  }
}

// --- 2. Meine Bestellungen (auch von der Übersicht genutzt) ---
async function kontoAppLadeBestellungen(nurFuerUebersicht) {
  const liste = document.getElementById('kontoBestellungenListe');

  if (kontoBestellungenCache === null) {
    try {
      const res = await fetch(`${BACKEND_URL}/konto/bestellungen`, { credentials: 'include' });
      if (!res.ok) throw new Error('Bestellungen konnten nicht geladen werden.');
      kontoBestellungenCache = await res.json();
    } catch (e) {
      console.error(e);
      kontoBestellungenCache = [];
      if (!nurFuerUebersicht) {
        liste.innerHTML = '<p class="konto-leer-hinweis">Deine Bestellungen konnten nicht geladen werden. Bitte versuche es erneut.</p>';
      }
      return;
    }
  }

  kontoUebersichtBestellungenAnzeigen();
  if (!nurFuerUebersicht) kontoBestellungslisteRendern();
}

function kontoUebersichtBestellungenAnzeigen() {
  const laufendeCard = document.getElementById('kontoUebersichtLaufendeCard');
  const laufendeInhalt = document.getElementById('kontoUebersichtLaufendeInhalt');
  const letzteCard = document.getElementById('kontoUebersichtLetzteCard');
  const letzteInhalt = document.getElementById('kontoUebersichtLetzteInhalt');

  const bestellungen = kontoBestellungenCache || [];
  // bestellungen sind serverseitig bereits nach erstellt_um DESC sortiert.
  // "Laufend" und "Letzte" schließen sich gegenseitig aus (laufend = noch nicht
  // fertig, letzte = bereits fertig) - dieselbe Bestellung kann also nie in
  // beiden Karten gleichzeitig auftauchen.
  const laufende = bestellungen.find(b => b.status !== 'fertig');
  const letzte = bestellungen.find(b => b.status === 'fertig');

  if (laufende) {
    laufendeCard.style.display = '';
    laufendeInhalt.innerHTML = kontoUebersichtZeileHtml(laufende);
  } else {
    laufendeCard.style.display = 'none';
  }

  if (letzte) {
    letzteCard.style.display = '';
    letzteInhalt.innerHTML = kontoUebersichtZeileHtml(letzte);
  } else {
    letzteCard.style.display = 'none';
  }
}

function kontoUebersichtZeileHtml(b) {
  return `
    <div class="konto-bestellung-haupt" style="margin-top:6px">
      <span class="konto-bestellung-nr">#${kontoBestellnummerKurz(b.order_id)} · ${kontoFormatGeld(b.gesamt)}</span>
      <span class="konto-bestellung-datum">${kontoFormatDatum(b.erstellt_um)}</span>
    </div>
    <span class="${kontoStatusBadgeKlasse(b.status)}" style="margin-top:8px;display:inline-block">${kontoStatusLabel(b.status)}</span>
  `;
}

function kontoBestellungslisteRendern() {
  const liste = document.getElementById('kontoBestellungenListe');
  const bestellungen = kontoBestellungenCache || [];

  if (bestellungen.length === 0) {
    liste.innerHTML = '<p class="konto-leer-hinweis">Du hast noch keine Bestellungen aufgegeben.</p>';
    return;
  }

  liste.innerHTML = bestellungen.map(b => kontoBestellungCardHtml(b)).join('');
}

function kontoBestellungCardHtml(b) {
  const artikelHtml = (b.artikel || []).map(a => `
    <div class="konto-artikel-zeile"><span>${kontoEscapeHtml(a.name)}</span><span>${kontoFormatGeld(a.preis)}</span></div>
  `).join('');

  const rabattZeilen = [];
  if (b.online_rabatt_betrag > 0) {
    rabattZeilen.push(`<div class="konto-rabatt-zeile"><span>Online-Rabatt (10%)</span><span>−${kontoFormatGeld(b.online_rabatt_betrag)}</span></div>`);
  }
  if (b.treue_rabatt_betrag > 0) {
    rabattZeilen.push(`<div class="konto-rabatt-zeile"><span>Treuebonus (10%)</span><span>−${kontoFormatGeld(b.treue_rabatt_betrag)}</span></div>`);
  }

  return `
    <div class="konto-bestellung-card" id="kontoBestellungCard-${b.order_id}">
      <div class="konto-bestellung-kopf" onclick="kontoBestellungUmschalten('${b.order_id}')">
        <div class="konto-bestellung-haupt">
          <span class="konto-bestellung-nr">#${kontoBestellnummerKurz(b.order_id)}</span>
          <span class="konto-bestellung-datum">${kontoFormatDatum(b.erstellt_um)}</span>
        </div>
        <div class="konto-bestellung-rechts">
          <span class="konto-bestellung-betrag">${kontoFormatGeld(b.gesamt)}</span>
          <span class="${kontoStatusBadgeKlasse(b.status)}">${kontoStatusLabel(b.status)}</span>
          <i data-feather="chevron-down" class="konto-bestellung-chevron"></i>
        </div>
      </div>
      <div class="konto-bestellung-details">
        <div class="konto-bestellung-meta">
          <span><strong>${b.bestellart === 'lieferung' ? 'Lieferung' : 'Abholung'}</strong></span>
          <span>Zahlung: <strong>${b.zahlung === 'kreditkarte' ? 'Kreditkarte' : 'Bar'}</strong></span>
        </div>
        ${artikelHtml}
        ${rabattZeilen.join('')}
        <div class="konto-bestellung-summe"><span>Gesamt</span><span>${kontoFormatGeld(b.gesamt)}</span></div>
      </div>
    </div>
  `;
}

function kontoEscapeHtml(text) {
  const div = document.createElement('div');
  div.textContent = text || '';
  return div.innerHTML;
}

function kontoBestellungUmschalten(orderId) {
  const card = document.getElementById(`kontoBestellungCard-${orderId}`);
  if (card) card.classList.toggle('aufgeklappt');
}

// --- 3. Treue & Rabatte ---
function kontoAppRenderTreue() {
  if (!aktuellerKunde) return;
  kontoRenderTreueBlock(
    document.getElementById('kontoTreueZahl'),
    document.getElementById('kontoTreueProgressBar'),
    document.getElementById('kontoTreueHinweis'),
  );
  document.getElementById('kontoTreueBonusBanner').style.display = aktuellerKunde.treue_bonus_frei ? 'flex' : 'none';
}

// --- 4. Persönliche Daten ---
function kontoAppRenderPersoenlich() {
  if (!aktuellerKunde) return;
  document.getElementById('kontoPersoVorname').textContent = aktuellerKunde.vorname;
  document.getElementById('kontoPersoNachname').textContent = aktuellerKunde.nachname;
  document.getElementById('kontoPersoEmail').textContent = aktuellerKunde.email;
  document.getElementById('kontoPersoTelefon').textContent = aktuellerKunde.telefon || '—';
  kontoPersoenlichBearbeitenUmschalten(false);
}

function kontoPersoenlichBearbeitenUmschalten(bearbeiten) {
  document.getElementById('kontoPersoenlichAnsicht').style.display = bearbeiten ? 'none' : 'block';
  document.getElementById('kontoPersoenlichForm').style.display = bearbeiten ? 'block' : 'none';
  document.getElementById('kontoPersoenlichFehler').style.display = 'none';
  if (bearbeiten && aktuellerKunde) {
    document.getElementById('kontoPersoInputVorname').value = aktuellerKunde.vorname;
    document.getElementById('kontoPersoInputNachname').value = aktuellerKunde.nachname;
    document.getElementById('kontoPersoInputTelefon').value = aktuellerKunde.telefon || '';
  }
}

async function kontoPersoenlichSpeichern(event) {
  event.preventDefault();
  const vorname = document.getElementById('kontoPersoInputVorname').value.trim();
  const nachname = document.getElementById('kontoPersoInputNachname').value.trim();
  const telefon = document.getElementById('kontoPersoInputTelefon').value.trim();
  const fehlerBox = document.getElementById('kontoPersoenlichFehler');
  const btn = document.getElementById('kontoPersoenlichSpeichernBtn');
  fehlerBox.style.display = 'none';
  btn.disabled = true;

  try {
    const res = await fetch(`${BACKEND_URL}/konto/profil`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'include',
      body: JSON.stringify({ vorname, nachname, telefon }),
    });
    const data = await res.json();
    if (res.ok) {
      aktuellerKunde.vorname = data.vorname;
      aktuellerKunde.nachname = data.nachname;
      aktuellerKunde.telefon = data.telefon;
      document.getElementById('nav-konto-vorname').textContent = aktuellerKunde.vorname;
      document.getElementById('nav-konto-vorname-mobil').textContent = aktuellerKunde.vorname;
      kontoAppRenderPersoenlich();
      zeigeMeldung('Deine Daten wurden aktualisiert.');
    } else {
      fehlerBox.textContent = data.detail || 'Speichern fehlgeschlagen.';
      fehlerBox.style.display = 'block';
    }
  } catch (e) {
    fehlerBox.textContent = 'Backend nicht erreichbar. Bitte später erneut versuchen.';
    fehlerBox.style.display = 'block';
    console.error(e);
  } finally {
    btn.disabled = false;
  }
}

// --- 5. Lieferadressen ---
// Lädt /konto/adressen genau einmal (gecacht in kontoAdressenCache) und liefert
// das Ergebnis als Promise zurück - gemeinsam verwendet von der Lieferadressen-
// Ansicht im Kundenkonto UND vom Checkout-Vorausfüllen weiter unten, damit es
// dafür keinen zweiten/separaten Datenweg zum selben Endpunkt gibt. Mehrere
// gleichzeitige Aufrufer (z. B. Login-Vorausfüllen und ein offener Lieferadressen-
// Tab) teilen sich denselben laufenden Request statt doppelt zu laden.
let kontoAdressenLadeFehler = false;
let kontoAdressenLadePromise = null;

function kontoAdressenSicherstellenGeladen() {
  if (kontoAdressenCache !== null) return Promise.resolve(kontoAdressenCache);
  if (!kontoAdressenLadePromise) {
    kontoAdressenLadePromise = fetch(`${BACKEND_URL}/konto/adressen`, { credentials: 'include' })
      .then(res => {
        if (!res.ok) throw new Error('Adressen konnten nicht geladen werden.');
        return res.json();
      })
      .then(data => {
        kontoAdressenCache = data;
        kontoAdressenLadeFehler = false;
        return kontoAdressenCache;
      })
      .catch(e => {
        console.error(e);
        kontoAdressenCache = [];
        kontoAdressenLadeFehler = true;
        return kontoAdressenCache;
      })
      .finally(() => {
        kontoAdressenLadePromise = null;
      });
  }
  return kontoAdressenLadePromise;
}

// ===== CHECKOUT: gespeicherte Standard-Lieferadresse vorausfüllen =====
// Reine Komfortfunktion für das EINE vorhandene Adressfeld im Bestellformular
// (#adresse - Straße/Hausnummer/PLZ/Ort als ein zusammenhängendes Textfeld;
// ein separates Feld für Adresszusatz/Etage/Klingelname existiert im aktuellen
// Bestellformular nicht, "Hinweis" ist ein allgemeines Notizfeld und wird
// deshalb bewusst NICHT dafür zweckentfremdet).
//
// Hier wird zunächst ausschließlich der TEXT vorausgefüllt. adresseGeoResult
// wird NICHT aus dem gespeicherten Text selbst "vertraut" oder festgeschrieben
// - stattdessen wird die vorausgefüllte Adresse im Anschluss automatisch über
// denselben Nominatim-Mechanismus geprüft wie eine manuell eingegebene Adresse
// (siehe checkoutAdresseAutoValidieren() weiter unten). Nur wenn diese Prüfung
// ein eindeutiges Ergebnis liefert, wird adresseGeoResult gesetzt. Schlägt die
// Prüfung fehl oder ist sie mehrdeutig, bleibt adresseGeoResult null und der
// Kunde muss seine Adresse beim Abschicken weiterhin ganz normal aus der
// Vorschlagsliste bestätigen, exakt wie bei jeder frei getippten Adresse auch
// (siehe abschicken()). So wird nie clientseitig eine Lieferberechtigung oder
// ein Liefergebiet aus der gespeicherten Adresse erfunden - es wird lediglich
// derselbe bestehende Prüfmechanismus automatisch für sie angestoßen.
let checkoutAdressePrefillLetzterWert = null; // der zuletzt AUTOMATISCH gesetzte Wert

async function checkoutAdressePrefillVersuchen() {
  if (!aktuellerKunde) return;       // nicht eingeloggt: Formular bleibt wie bisher
  if (bestellart !== 'lieferung') return;

  const feld = document.getElementById('adresse');
  if (!feld) return;

  const adressen = await kontoAdressenSicherstellenGeladen();
  const standard = (adressen || []).find(a => a.ist_standard);
  if (!standard) return;             // keine gespeicherte Standardadresse: Formular bleibt wie bisher

  const vorschlag = `${standard.strasse} ${standard.hausnummer}, ${standard.plz} ${standard.ort}`.trim();

  // Nur vorausfüllen, wenn das Feld noch leer ist ODER noch exakt unseren
  // zuletzt automatisch eingetragenen Vorschlag enthält. Eine zwischenzeitliche
  // manuelle Eingabe des Kunden (auch beim Hin- und Herwechseln zwischen
  // Lieferung und Abholung) wird dadurch nie überschrieben.
  const aktuellerWert = feld.value.trim();
  if (aktuellerWert !== '' && aktuellerWert !== checkoutAdressePrefillLetzterWert) return;

  feld.value = vorschlag;
  checkoutAdressePrefillLetzterWert = vorschlag;

  // Komfort-Erweiterung: dieselbe Adresse zusätzlich automatisch validieren
  // (siehe unten) - absichtlich nicht abgewartet, damit das Vorausfüllen des
  // Textfelds selbst nicht auf den Netzwerk-Roundtrip warten muss.
  checkoutAdresseAutoValidieren(vorschlag);
}

// Validiert/geocodiert eine automatisch vorausgefüllte Adresse über denselben
// Nominatim-Mechanismus wie die manuelle Vorschlagsliste (ladeVorschlaege()),
// und wertet ein eindeutiges Ergebnis über dieselbe geoErgebnisAuswerten()-
// Logik aus wie eine manuelle Auswahl in waehleAdresse(). Im Unterschied zu
// waehleAdresse() wird der Text von #adresse hier NICHT überschrieben (er ist
// bereits korrekt) - nur adresseGeoResult und die #lieferstatus-Anzeige werden
// bei Erfolg gesetzt.
//
// adresseGeoResult wird nur gesetzt, wenn die Suche nach exakt diesem Text
// genau EIN Ergebnis liefert (eindeutig). Liefert sie kein oder mehrere
// Ergebnisse, bleibt adresseGeoResult unangetastet (null) und das bisherige
// Verhalten (manuelle Bestätigung nötig) bleibt bestehen; bei mehreren
// Ergebnissen wird zusätzlich direkt die bereits geladene Vorschlagsliste
// angezeigt, damit der Kunde nicht erneut tippen muss, um sie zu sehen.
let checkoutAdresseAutoValidierungFuer = null; // welcher Text wurde zuletzt automatisch geprüft (Dedup gegen wiederholte Anfragen bei Bestellart-Wechseln)

async function checkoutAdresseAutoValidieren(adresseText) {
  if (checkoutAdresseAutoValidierungFuer === adresseText) return; // bereits geprüft - kein erneuter Request
  checkoutAdresseAutoValidierungFuer = adresseText;

  const url = `https://nominatim.openstreetmap.org/search?format=json&q=${encodeURIComponent(adresseText)}&countrycodes=de&limit=5&addressdetails=1`;
  let data;
  try {
    const res = await fetch(url, { headers: { 'Accept-Language': 'de' } });
    data = await res.json();
  } catch (e) {
    console.error('Nominatim Fehler (Auto-Validierung):', e);
    return;
  }

  // Zwischenzeitlich könnte der Kunde das Feld bereits manuell verändert oder
  // auf Abholung umgeschaltet haben, während die Anfrage lief - dann nicht
  // mehr nachträglich in adresseGeoResult/#lieferstatus eingreifen.
  const feld = document.getElementById('adresse');
  if (!feld || feld.value.trim() !== adresseText || bestellart !== 'lieferung') return;

  if (!data || data.length === 0) return;   // kein Treffer: bisheriges Verhalten (Gate bleibt bestehen)

  if (data.length > 1) {
    zeigeVorschlaege(data);                 // mehrdeutig: Vorschlagsliste direkt anzeigen statt erneut tippen zu müssen
    return;
  }

  // Genau ein eindeutiges Ergebnis: exakt dieselbe Auswertung wie bei
  // manueller Auswahl - der Feldtext bleibt dabei bewusst unverändert.
  geoErgebnisAuswerten(data[0]);
}

async function kontoAppLadeAdressen() {
  const liste = document.getElementById('kontoAdressenListe');
  await kontoAdressenSicherstellenGeladen();
  if (kontoAdressenLadeFehler) {
    liste.innerHTML = '<p class="konto-leer-hinweis">Deine Adressen konnten nicht geladen werden. Bitte versuche es erneut.</p>';
    return;
  }
  kontoAdressenlisteRendern();
}

function kontoAdressenlisteRendern() {
  const liste = document.getElementById('kontoAdressenListe');
  const adressen = kontoAdressenCache || [];

  if (adressen.length === 0) {
    liste.innerHTML = '<p class="konto-leer-hinweis">Du hast noch keine Lieferadresse gespeichert.</p>';
    return;
  }

  liste.innerHTML = adressen.map(a => `
    <div class="konto-adresse-card">
      <div class="konto-adresse-zeilen">
        ${a.ist_standard ? '<span class="konto-standard-badge">Standard</span><br>' : ''}
        ${kontoEscapeHtml(a.strasse)} ${kontoEscapeHtml(a.hausnummer)}<br>
        ${kontoEscapeHtml(a.plz)} ${kontoEscapeHtml(a.ort)}
        ${a.zusatz ? `<br><span class="konto-adresse-zusatz">${kontoEscapeHtml(a.zusatz)}</span>` : ''}
      </div>
      <div class="konto-adresse-aktionen">
        ${a.ist_standard ? '' : `<button type="button" class="konto-adresse-aktion-btn" onclick="kontoAdresseStandardSetzen(${a.id})">Als Standard</button>`}
        <button type="button" class="konto-adresse-aktion-btn" onclick="kontoAdresseFormOeffnen(${a.id})">Bearbeiten</button>
        <button type="button" class="konto-adresse-aktion-btn konto-loeschen-link" onclick="kontoAdresseLoeschen(${a.id})">Löschen</button>
      </div>
    </div>
  `).join('');
}

function kontoAdresseFormOeffnen(adresseId) {
  const form = document.getElementById('kontoAdresseForm');
  document.getElementById('kontoAdresseFehler').style.display = 'none';
  document.getElementById('kontoAdresseFormId').value = adresseId || '';

  if (adresseId) {
    const a = (kontoAdressenCache || []).find(x => x.id === adresseId);
    document.getElementById('kontoAdresseStrasse').value = a ? a.strasse : '';
    document.getElementById('kontoAdresseHausnummer').value = a ? a.hausnummer : '';
    document.getElementById('kontoAdressePlz').value = a ? a.plz : '';
    document.getElementById('kontoAdresseOrt').value = a ? a.ort : '';
    document.getElementById('kontoAdresseZusatz').value = a ? (a.zusatz || '') : '';
  } else {
    document.getElementById('kontoAdresseStrasse').value = '';
    document.getElementById('kontoAdresseHausnummer').value = '';
    document.getElementById('kontoAdressePlz').value = '';
    document.getElementById('kontoAdresseOrt').value = '';
    document.getElementById('kontoAdresseZusatz').value = '';
  }

  form.style.display = 'block';
  document.getElementById('kontoAdresseHinzufuegenBtn').style.display = 'none';
  form.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function kontoAdresseFormSchliessen() {
  document.getElementById('kontoAdresseForm').style.display = 'none';
  document.getElementById('kontoAdresseHinzufuegenBtn').style.display = 'inline-flex';
}

async function kontoAdresseSpeichern(event) {
  event.preventDefault();
  const adresseId = document.getElementById('kontoAdresseFormId').value;
  const body = {
    strasse: document.getElementById('kontoAdresseStrasse').value.trim(),
    hausnummer: document.getElementById('kontoAdresseHausnummer').value.trim(),
    plz: document.getElementById('kontoAdressePlz').value.trim(),
    ort: document.getElementById('kontoAdresseOrt').value.trim(),
    zusatz: document.getElementById('kontoAdresseZusatz').value.trim(),
  };
  const fehlerBox = document.getElementById('kontoAdresseFehler');
  const btn = document.getElementById('kontoAdresseSpeichernBtn');
  fehlerBox.style.display = 'none';
  btn.disabled = true;

  const url = adresseId
    ? `${BACKEND_URL}/konto/adressen/${adresseId}/aktualisieren`
    : `${BACKEND_URL}/konto/adressen`;

  try {
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'include',
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (res.ok) {
      kontoAdressenCache = null; // neu laden, Standard-Logik kann sich serverseitig verschoben haben
      kontoAdresseFormSchliessen();
      await kontoAppLadeAdressen();
      zeigeMeldung(adresseId ? 'Adresse aktualisiert.' : 'Adresse gespeichert.');
    } else {
      fehlerBox.textContent = data.detail || 'Speichern fehlgeschlagen.';
      fehlerBox.style.display = 'block';
    }
  } catch (e) {
    fehlerBox.textContent = 'Backend nicht erreichbar. Bitte später erneut versuchen.';
    fehlerBox.style.display = 'block';
    console.error(e);
  } finally {
    btn.disabled = false;
  }
}

async function kontoAdresseLoeschen(adresseId) {
  if (!confirm('Diese Adresse wirklich löschen?')) return;
  try {
    const res = await fetch(`${BACKEND_URL}/konto/adressen/${adresseId}/loeschen`, {
      method: 'POST',
      credentials: 'include',
    });
    if (res.ok) {
      kontoAdressenCache = null;
      await kontoAppLadeAdressen();
      zeigeMeldung('Adresse gelöscht.');
    } else {
      zeigeMeldung('Adresse konnte nicht gelöscht werden.');
    }
  } catch (e) {
    console.error(e);
    zeigeMeldung('Backend nicht erreichbar.');
  }
}

async function kontoAdresseStandardSetzen(adresseId) {
  try {
    const res = await fetch(`${BACKEND_URL}/konto/adressen/${adresseId}/standard`, {
      method: 'POST',
      credentials: 'include',
    });
    if (res.ok) {
      kontoAdressenCache = null;
      await kontoAppLadeAdressen();
    } else {
      zeigeMeldung('Standardadresse konnte nicht gesetzt werden.');
    }
  } catch (e) {
    console.error(e);
    zeigeMeldung('Backend nicht erreichbar.');
  }
}

// --- 6. Sicherheit ---
function kontoPasswortSichtbarkeitUmschalten(feldId, btn) {
  const feld = document.getElementById(feldId);
  const sichtbar = feld.type === 'text';
  feld.type = sichtbar ? 'password' : 'text';
  if (btn) btn.innerHTML = `<i data-feather="${sichtbar ? 'eye' : 'eye-off'}"></i>`;
  if (window.feather) feather.replace();
}

async function kontoPasswortAendernSenden(event) {
  event.preventDefault();
  const aktuelles_passwort = document.getElementById('kontoPasswortAktuell').value;
  const neues_passwort = document.getElementById('kontoPasswortNeu').value;
  const neues_passwort_wiederholen = document.getElementById('kontoPasswortWiederholen').value;
  const fehlerBox = document.getElementById('kontoPasswortFehler');
  const btn = document.getElementById('kontoPasswortSpeichernBtn');
  fehlerBox.style.display = 'none';

  if (neues_passwort !== neues_passwort_wiederholen) {
    fehlerBox.textContent = 'Die neuen Passwörter stimmen nicht überein.';
    fehlerBox.style.display = 'block';
    return;
  }

  btn.disabled = true;
  try {
    const res = await fetch(`${BACKEND_URL}/konto/passwort`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'include',
      body: JSON.stringify({ aktuelles_passwort, neues_passwort, neues_passwort_wiederholen }),
    });
    const data = await res.json();
    if (res.ok) {
      // main.py konto_passwort_aendern() beendet ALLE Sessions dieses Kunden
      // (auch die gerade benutzte) - keine unsichere Abkürzung. Die aktuelle
      // Sitzung ist also jetzt ebenfalls ungültig; wir melden den Kunden daher
      // auch clientseitig konsequent ab und bitten um eine erneute Anmeldung.
      document.getElementById('kontoPasswortForm').reset();
      schliesseKontoPanel();
      setKontoStatus(null);
      zeigeMeldung('Passwort geändert. Bitte melde dich erneut an.');
    } else {
      fehlerBox.textContent = data.detail || 'Passwort konnte nicht geändert werden.';
      fehlerBox.style.display = 'block';
    }
  } catch (e) {
    fehlerBox.textContent = 'Backend nicht erreichbar. Bitte später erneut versuchen.';
    fehlerBox.style.display = 'block';
    console.error(e);
  } finally {
    btn.disabled = false;
  }
}

async function kontoAndereGeraeteAbmelden() {
  try {
    const res = await fetch(`${BACKEND_URL}/konto/sessions/andere-abmelden`, {
      method: 'POST',
      credentials: 'include',
    });
    if (res.ok) {
      zeigeMeldung('Du wurdest von allen anderen Geräten abgemeldet.');
    } else {
      zeigeMeldung('Das hat leider nicht funktioniert. Bitte versuche es erneut.');
    }
  } catch (e) {
    console.error(e);
    zeigeMeldung('Backend nicht erreichbar.');
  }
}

// --- 7. Einstellungen ---
function kontoKontoLoeschenUmschalten(oeffnen) {
  document.getElementById('kontoLoeschenForm').style.display = oeffnen ? 'block' : 'none';
  document.getElementById('kontoLoeschenOeffnenBtn').style.display = oeffnen ? 'none' : 'inline-flex';
  document.getElementById('kontoLoeschenFehler').style.display = 'none';
  document.getElementById('kontoLoeschenPasswort').value = '';
}

async function kontoKontoLoeschenSenden(event) {
  event.preventDefault();
  const passwort = document.getElementById('kontoLoeschenPasswort').value;
  const fehlerBox = document.getElementById('kontoLoeschenFehler');
  fehlerBox.style.display = 'none';

  if (!confirm('Dein Konto wird deaktiviert und deine persönlichen Daten werden anonymisiert. Das kann nicht rückgängig gemacht werden. Wirklich fortfahren?')) {
    return;
  }

  try {
    const res = await fetch(`${BACKEND_URL}/konto/account/loeschen`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'include',
      body: JSON.stringify({ passwort }),
    });
    const data = await res.json();
    if (res.ok) {
      schliesseKontoPanel();
      setKontoStatus(null);
      zeigeMeldung('Dein Konto wurde gelöscht.');
    } else {
      fehlerBox.textContent = data.detail || 'Konto konnte nicht gelöscht werden.';
      fehlerBox.style.display = 'block';
    }
  } catch (e) {
    fehlerBox.textContent = 'Backend nicht erreichbar. Bitte später erneut versuchen.';
    fehlerBox.style.display = 'block';
    console.error(e);
  }
}

document.addEventListener('DOMContentLoaded', ladeKontoStatus);

// Öffnet automatisch das Anmelden-Formular, wenn die Seite mit ?login=1 aufgerufen
// wird (z. B. nach Klick auf "Jetzt anmelden" von email-bestaetigt.html aus).
document.addEventListener('DOMContentLoaded', () => {
  const params = new URLSearchParams(window.location.search);
  if (params.get('login') === '1') {
    oeffneKontoModal('login');
  }
});
