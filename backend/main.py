from fastapi import FastAPI, Request, Response, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel
from typing import List, Optional
import os
import json
import re
import sqlite3
import secrets
import uuid
import hashlib
import requests
import zipfile
import io
import tempfile
import shutil
import threading
import time
import base64
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import stripe
import bcrypt
from dotenv import load_dotenv

load_dotenv()  # Liest die .env Datei im gleichen Ordner

app = FastAPI()

# ===== CORS / ERLAUBTE ORIGINS =====
# Lokal (ohne gesetzte Umgebungsvariable CORS_ALLOWED_ORIGINS) bleiben genau die
# bisherigen Entwicklungs-Origins erlaubt: VS Code Live Server fuer das Frontend
# (Port 5500) und der lokale Webserver fuer das Dashboard (Port 8080, siehe
# dashboard-starten.bat). Fuer den produktiven Betrieb in der .env auf die
# tatsaechliche(n) Produktions-Origin(s) setzen, mehrere durch Komma getrennt, z.B.
# CORS_ALLOWED_ORIGINS=https://www.pizzeria-pinocchio.de
# Bewusst KEIN Wildcard "*" als Fallback: zusammen mit allow_credentials=True waere
# das unsicher, da sonst jede beliebige Website mit Cookies auf dieses Backend
# zugreifen koennte.
_CORS_ORIGINS_LOKAL_STANDARD = [
    "http://localhost:5500",
    "http://127.0.0.1:5500",
    "http://localhost:8080",
    "http://127.0.0.1:8080",
]
_cors_origins_env = os.getenv("CORS_ALLOWED_ORIGINS", "").strip()
if _cors_origins_env:
    CORS_ALLOWED_ORIGINS = [o.strip() for o in _cors_origins_env.split(",") if o.strip()]
else:
    CORS_ALLOWED_ORIGINS = _CORS_ORIGINS_LOKAL_STANDARD

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ===== STRIPE KONFIGURATION =====
# Trage hier deinen Stripe Secret Key ein (aus https://dashboard.stripe.com/apikeys)
stripe.api_key = os.getenv("STRIPE_SECRET_KEY")
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "whsec_HIER_WEBHOOK_SECRET_EINTRAGEN")
# URL deiner Webseite (für Weiterleitung nach Zahlung)
SITE_URL = os.getenv("SITE_URL", "http://localhost:5500")

# ===== DASHBOARD-ZUGANG (fürs Bestell-Dashboard) =====
# Sicherheitsmassnahme vor dem ersten oeffentlichen (Render-)Deployment: kein
# stiller Fallback mehr auf die frueheren, im Quellcode sichtbaren Standardwerte
# ("pinocchio" / "bitte_in_env_aendern") - fehlen DASHBOARD_USER/DASHBOARD_PASSWORD,
# sind sie leer, oder enthalten sie noch genau diese unsicheren Standardwerte,
# startet das Backend gar nicht erst (RuntimeError beim Import/Start). Betrifft nur
# den Fall fehlender/unsicherer Werte: wer lokal (wie bisher) eigene Werte in
# backend/.env gesetzt hat, ist davon nicht betroffen und startet unveraendert.
_DASHBOARD_UNSICHERE_STANDARDWERTE = {"pinocchio", "bitte_in_env_aendern"}
DASHBOARD_USER = os.getenv("DASHBOARD_USER", "").strip()
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "").strip()
if (
    not DASHBOARD_USER
    or not DASHBOARD_PASSWORD
    or DASHBOARD_USER in _DASHBOARD_UNSICHERE_STANDARDWERTE
    or DASHBOARD_PASSWORD in _DASHBOARD_UNSICHERE_STANDARDWERTE
):
    raise RuntimeError(
        "DASHBOARD_USER/DASHBOARD_PASSWORD fehlen, sind leer oder enthalten einen "
        "unsicheren Standardwert. Bitte beide in der .env (lokal) bzw. in den "
        "Environment Variables (Render) auf eigene, sichere Werte setzen. Start "
        "abgebrochen."
    )

# ===== STAGING-ZUGANGSBESCHRAENKUNG (optional, fuers Render-Testdeployment) =====
# Bei STAGING_MODE=true duerfen ausschliesslich die in STAGING_ERLAUBTE_TESTER
# gelisteten E-Mail-Adressen (kommagetrennt) neue Kundenkonten registrieren oder
# Bestellungen/Checkout-Sessions ausloesen - durchgesetzt sowohl in /auth/register
# als auch in /bestellen und /checkout-session. Die Pruefung in /bestellen und
# /checkout-session verwendet die E-Mail des bereits eingeloggten Kunden, nicht
# nur den Registrierungszeitpunkt - ein BESTANDSkonto mit nicht gelisteter E-Mail
# kann die Beschraenkung dadurch nicht umgehen. Standardmaessig (STAGING_MODE
# nicht gesetzt oder nicht "true") komplett deaktiviert - lokaler Betrieb bleibt
# dadurch unveraendert. Spaeter jederzeit per Environment Variable abschaltbar
# (STAGING_MODE=false oder Variable entfernen), ohne Codeaenderung.
STAGING_MODE = os.getenv("STAGING_MODE", "false").strip().lower() == "true"
STAGING_ERLAUBTE_TESTER = {
    e.strip().lower() for e in os.getenv("STAGING_ERLAUBTE_TESTER", "").split(",") if e.strip()
}


def staging_zugang_erlaubt(email: str) -> bool:
    if not STAGING_MODE:
        return True
    return (email or "").strip().lower() in STAGING_ERLAUBTE_TESTER


# ===== E-MAIL (Brevo, transaktionale E-Mails) =====
# Zugangsdaten kommen ausschließlich aus der .env / den Server-Umgebungsvariablen.
# Es liegen niemals Zugangsdaten, SMTP-Passwörter oder API-Keys im Frontend.
BREVO_API_KEY = os.getenv("BREVO_API_KEY", "")
MAIL_ABSENDER_ADRESSE = os.getenv("MAIL_ABSENDER_ADRESSE", "")
MAIL_ABSENDER_NAME = os.getenv("MAIL_ABSENDER_NAME", "Pizzeria Pinocchio")

# ===== KUNDENKONTEN: E-MAIL-VERIFIZIERUNG =====
# BACKEND_URL: Basis-URL, unter der DIESES Backend selbst erreichbar ist (nicht zu
# verwechseln mit SITE_URL, das ist die Frontend-Adresse). Der Verifikations-Link in
# der E-Mail zeigt direkt auf einen Backend-Endpunkt, es gibt noch keine
# Kundenoberfläche. Für den echten Betrieb in der .env auf die tatsächliche
# öffentlich erreichbare Backend-Adresse setzen (z.B. https://api.pizzeria-pinocchio.de).
BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8000")
VERIFIKATIONS_GUELTIGKEIT = timedelta(hours=24)
# Einfache serverseitige Sperre gegen unbegrenztes erneutes Anfordern der
# Verifikations-Mail (siehe /auth/resend-verification).
RESEND_VERIFIKATION_SPERRE = timedelta(seconds=60)

# ===== KUNDENKONTEN: LOGIN / SESSION =====
SESSION_COOKIE_NAME = "kunden_session"
SESSION_GUELTIGKEIT = timedelta(days=30)
# Muss lokal über HTTP testbar bleiben (Secure-Cookies werden ohne HTTPS vom Browser
# verworfen); im echten Betrieb in der .env auf "true" setzen, sobald die Seite über
# HTTPS läuft.
SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "false").strip().lower() == "true"
# Konstanter Dummy-Hash für den Fall einer unbekannten E-Mail beim Login: bcrypt wird
# so IMMER aufgerufen (bekannte wie unbekannte Adresse), damit die Antwortzeit keinen
# Rückschluss darauf zulässt, ob ein Konto mit der angegebenen E-Mail existiert.
DUMMY_PASSWORT_HASH = bcrypt.hashpw(b"dummy-passwort-fuer-konstante-antwortzeit", bcrypt.gensalt()).decode("utf-8")

security = HTTPBasic()


def pruefe_dashboard_login(request: Request, credentials: HTTPBasicCredentials = Depends(security)):
    # Rate Limiting VOR der eigentlichen Pruefung: ein IP, das gerade gesperrt ist,
    # bekommt sofort 429 - ohne dass ueberhaupt erst (nutzlos) die Zugangsdaten
    # verglichen werden. HTTPBasic-Zugangsdaten werden vom Browser bei JEDEM
    # Request automatisch mitgeschickt (auch beim normalen 10s-Polling der
    # Bestellliste) - gezaehlt werden deshalb bewusst NUR fehlgeschlagene
    # Versuche (siehe rate_limit_ereignis_aufzeichnen() unten), nie erfolgreiche,
    # sonst wuerde das ganz normale Dashboard-Polling versehentlich selbst gegen
    # das eigene Limit laufen.
    ip = echte_client_ip(request)
    schluessel = f"dashboard_login:ip:{ip}"
    rate_limit_pruefen(schluessel, DASHBOARD_LOGIN_RATE_LIMIT_MAX, DASHBOARD_LOGIN_RATE_LIMIT_FENSTER)

    richtiger_user = secrets.compare_digest(credentials.username, DASHBOARD_USER)
    richtiges_passwort = secrets.compare_digest(credentials.password, DASHBOARD_PASSWORD)
    if not (richtiger_user and richtiges_passwort):
        rate_limit_ereignis_aufzeichnen(schluessel)
        raise HTTPException(
            status_code=401,
            detail="Falscher Benutzername oder Passwort",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


# ===== DATENBANK (SQLite) =====
# Lokal (ohne gesetzte Umgebungsvariable DB_PFAD) weiterhin exakt die bisherige Datei
# direkt neben main.py. Ist DB_PFAD gesetzt (z.B. auf einen Render Persistent Disk
# Mountpfad wie /var/data/bestellungen.db), wird stattdessen dieser Pfad verwendet -
# fuer dauerhaften Speicher im produktiven Betrieb. Keine Migration bestehender Daten.
_DB_PFAD_LOKAL_STANDARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bestellungen.db")
DB_PFAD = os.getenv("DB_PFAD", _DB_PFAD_LOKAL_STANDARD)


def get_db():
    conn = sqlite3.connect(DB_PFAD)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bestellungen (
            id TEXT PRIMARY KEY,
            erstellt_um TEXT NOT NULL,
            name TEXT NOT NULL,
            telefon TEXT NOT NULL,
            adresse TEXT NOT NULL,
            hinweis TEXT,
            artikel_json TEXT NOT NULL,
            gesamt REAL NOT NULL,
            zahlung TEXT NOT NULL,
            status TEXT NOT NULL,
            eta_minuten INTEGER,
            eta_gesetzt_um TEXT
        )
    """)
    # Migration: bestellart wurde nachträglich ergänzt. Bestehende Datenbanken
    # (vor dieser Änderung angelegt) bekommen die Spalte per ALTER TABLE dazu,
    # ohne dass vorhandene Bestellungen verloren gehen.
    vorhandene_spalten = {row["name"] for row in conn.execute("PRAGMA table_info(bestellungen)")}
    if "bestellart" not in vorhandene_spalten:
        conn.execute("ALTER TABLE bestellungen ADD COLUMN bestellart TEXT NOT NULL DEFAULT 'lieferung'")
    # Migration: E-Mail-Adresse wurde nachträglich ergänzt (für Bestell- und
    # ETA-Bestätigungsmails). Bestehende Datenbanken bekommen die Spalte per
    # ALTER TABLE dazu, ohne dass vorhandene Bestellungen verloren gehen.
    if "email" not in vorhandene_spalten:
        conn.execute("ALTER TABLE bestellungen ADD COLUMN email TEXT NOT NULL DEFAULT ''")

    # Migration: Kundenkonten, Neukunden- & Treuerabatt (siehe Implementierungsplan-Dokument).
    # Schritt 1 legt ausschließlich additiv neue Spalten/Tabellen an. Es wird nichts
    # umbenannt, entfernt oder neu erstellt; bestehende Bestellungen bleiben unverändert.
    if "kunde_id" not in vorhandene_spalten:
        # Verweist auf kunden.id, sobald eine Bestellung während eines Logins aufgegeben
        # wurde. Bleibt NULL für alle heutigen (Gast-)Bestellungen.
        conn.execute("ALTER TABLE bestellungen ADD COLUMN kunde_id INTEGER")
    if "rabatt_typ" not in vorhandene_spalten:
        # NULL, "neukunde" oder "treue" – wird ausschließlich serverseitig gesetzt.
        conn.execute("ALTER TABLE bestellungen ADD COLUMN rabatt_typ TEXT")
    if "rabatt_betrag" not in vorhandene_spalten:
        conn.execute("ALTER TABLE bestellungen ADD COLUMN rabatt_betrag REAL NOT NULL DEFAULT 0")
    # Migration: Online-Rabatt + Treuebonus (ersetzt den bisherigen Neukundenrabatt,
    # siehe Analyse/Freigabe vom 06.10.). rabatt_typ/rabatt_betrag bleiben als
    # Gesamt-Summe weiter gültig (Legacy-Werte wie "neukunde" bleiben historisch
    # unverändert erhalten); die beiden neuen Spalten liefern zusätzlich die für
    # die getrennte Anzeige ("Online-Rabatt 10%" / "Treuebonus 10%") nötige
    # Aufschlüsselung, die mit zwei Werten in einer Spalte nicht abbildbar wäre.
    if "online_rabatt_betrag" not in vorhandene_spalten:
        conn.execute("ALTER TABLE bestellungen ADD COLUMN online_rabatt_betrag REAL NOT NULL DEFAULT 0")
    if "treue_rabatt_betrag" not in vorhandene_spalten:
        conn.execute("ALTER TABLE bestellungen ADD COLUMN treue_rabatt_betrag REAL NOT NULL DEFAULT 0")

    # Migration: Security-Fix #3 (siehe Security-Audit) - separate, kryptografisch
    # zufaellige Tracking-ID fuer die OEFFENTLICHE Bestellverfolgung (/status/...).
    # Die bisherige kurze order_id (8 Hex-Zeichen, nur 32 Bit Entropie) bleibt
    # unveraendert die sichtbare interne Bestellnummer (Dashboard, Bon,
    # Mail-Betreff usw.) - oeffentlich abrufbar ist /status/... ab sofort
    # ausschliesslich ueber diesen neuen Token (256 Bit, secrets.token_urlsafe()),
    # nie mehr ueber die order_id allein. Rein additiv: bestehende Bestellungen
    # bleiben vollstaendig erhalten. Jede Zeile OHNE Token (alle vor diesem Fix
    # angelegten Bestellungen) bekommt unten sofort rueckwirkend einen eigenen,
    # einmaligen Token zugewiesen - bewusst KEINE Uebergangsloesung, bei der die
    # alte kurze ID weiterhin dauerhaft oeffentlich funktionieren wuerde.
    if "tracking_token" not in vorhandene_spalten:
        conn.execute("ALTER TABLE bestellungen ADD COLUMN tracking_token TEXT")
    for zeile in conn.execute("SELECT id FROM bestellungen WHERE tracking_token IS NULL").fetchall():
        conn.execute(
            "UPDATE bestellungen SET tracking_token = ? WHERE id = ?",
            (secrets.token_urlsafe(32), zeile["id"]),
        )
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_bestellungen_tracking_token
        ON bestellungen(tracking_token)
    """)

    # Kundenkonten.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS kunden (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vorname TEXT NOT NULL,
            nachname TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            passwort_hash TEXT NOT NULL,
            email_verifiziert INTEGER NOT NULL DEFAULT 0,
            erstellt_um TEXT NOT NULL,
            neukundenrabatt_verwendet INTEGER NOT NULL DEFAULT 0,
            treue_zaehler INTEGER NOT NULL DEFAULT 0
        )
    """)
    # Migration: ausgebautes Kundenkonto (Übersicht/Bestellungen/Treue & Rabatte/
    # Persönliche Daten/Lieferadressen/Sicherheit/Einstellungen). Rein additiv -
    # bestehende Konten/Bestellungen bleiben unverändert, neue Spalten bekommen
    # unschädliche Defaults.
    kunden_spalten = {row["name"] for row in conn.execute("PRAGMA table_info(kunden)")}
    if "telefon" not in kunden_spalten:
        conn.execute("ALTER TABLE kunden ADD COLUMN telefon TEXT NOT NULL DEFAULT ''")
    if "geloescht_um" not in kunden_spalten:
        # NULL = aktives Konto. Gesetzt = "Konto löschen" (siehe konto_account_loeschen()):
        # Name/E-Mail/Telefon werden anonymisiert, der Passwort-Hash durch einen
        # unbrauchbaren Zufallswert ersetzt, alle Sessions beendet - die Zeile selbst
        # bleibt erhalten, damit kunde_id-Verweise in bestellungen/treue_ereignisse/
        # rabatt_reservierungen (abrechnungs-/buchhaltungsrelevant) gültig bleiben.
        conn.execute("ALTER TABLE kunden ADD COLUMN geloescht_um TEXT")

    # Gespeicherte Lieferadressen (Schritt: Kundenkonto-Ausbau). Rein additiv, völlig
    # unabhängig von der bestehenden Liefergebiet-/Adressvalidierung in
    # berechne_bestellung()/liefergebiet_bestimmen() - diese Tabelle ist aktuell nur
    # Verwaltung/Anzeige im Kundenkonto, wird NICHT in /bestellen oder
    # /checkout-session gelesen oder geprüft, und ändert an deren Ablauf nichts.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS kunden_adressen (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kunde_id INTEGER NOT NULL,
            strasse TEXT NOT NULL,
            hausnummer TEXT NOT NULL,
            plz TEXT NOT NULL,
            ort TEXT NOT NULL,
            zusatz TEXT NOT NULL DEFAULT '',
            ist_standard INTEGER NOT NULL DEFAULT 0,
            erstellt_um TEXT NOT NULL
        )
    """)

    # Tokens zur Bestätigung der E-Mail-Adresse bei der Registrierung.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_verifikationen (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kunde_id INTEGER NOT NULL,
            token TEXT NOT NULL UNIQUE,
            erstellt_um TEXT NOT NULL,
            ablauf_um TEXT NOT NULL,
            verwendet INTEGER NOT NULL DEFAULT 0
        )
    """)

    # Serverseitig gespeicherte Login-Sessions (opaker Token im Cookie).
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            kunde_id INTEGER NOT NULL,
            erstellt_um TEXT NOT NULL,
            laeuft_ab_um TEXT NOT NULL
        )
    """)

    # Ein Eintrag pro Bestellung, die einen Treue-Fortschrittspunkt ausgelöst hat.
    # order_id ist UNIQUE: das ist die zentrale Absicherung gegen doppelte Vergabe.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS treue_ereignisse (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kunde_id INTEGER NOT NULL,
            order_id TEXT NOT NULL UNIQUE,
            erstellt_um TEXT NOT NULL,
            zaehlerstand_danach INTEGER NOT NULL
        )
    """)

    # Reservierung/Verbrauch/Freigabe von Neukunden- und Treuerabatten, insbesondere
    # für Bestellungen, die zunächst auf eine Stripe-Zahlung warten.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS rabatt_reservierungen (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT NOT NULL,
            kunde_id INTEGER NOT NULL,
            rabatt_typ TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'reserviert',
            erstellt_um TEXT NOT NULL
        )
    """)
    # Treuebonus-System: pro Kunde darf gleichzeitig höchstens EINE offene
    # ('reserviert') Treue-Reservierung existieren - dieser partielle UNIQUE-Index
    # erzwingt das atomar auf DB-Ebene (siehe treue_bonus_reservieren()). Ein
    # zweiter gleichzeitiger INSERT-Versuch für denselben Kunden schlägt mit
    # IntegrityError fehl, statt dass zwei parallel offene Bestellungen beide
    # den 20%-Bonus bekommen könnten.
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_rabatt_reservierungen_aktive_treue
        ON rabatt_reservierungen(kunde_id)
        WHERE rabatt_typ = 'treue' AND status = 'reserviert'
    """)

    # Rein informative Hinweise für das Dashboard bei möglichem Mehrfachkonto-Missbrauch
    # des Neukundenrabatts. Blockiert nichts automatisch.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS risiko_meldungen (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kunde_id INTEGER NOT NULL,
            grund TEXT NOT NULL,
            erstellt_um TEXT NOT NULL
        )
    """)

    # ===== Rate Limiting / Brute-Force-Schutz (siehe rate_limit_pruefen() unten) =====
    # Jede Zeile ist ein einzelnes gezaehltes Ereignis (z.B. ein fehlgeschlagener
    # Loginversuch) zu einem Schluessel (z.B. "login:ip:1.2.3.4" oder
    # "login:email:max@beispiel.de"). Die Pruefung zaehlt nur noch Zeilen
    # innerhalb eines gleitenden Zeitfensters - aeltere Ereignisse fallen von
    # selbst aus der Zaehlung, eine Sperre loest sich dadurch automatisch wieder
    # (temporaer, nie dauerhaft). Bewusst keine externe Infrastruktur (z.B.
    # Redis): dieselbe SQLite-Datei, die der Dienst ohnehin schon fuer alles
    # andere nutzt, reicht fuer dieses Projekt vollkommen aus.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS rate_limit_ereignisse (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            schluessel TEXT NOT NULL,
            zeitpunkt TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_rate_limit_schluessel_zeitpunkt
        ON rate_limit_ereignisse(schluessel, zeitpunkt)
    """)

    conn.commit()
    conn.close()


init_db()


# ===== RATE LIMITING / BRUTE-FORCE-SCHUTZ =====
# Siehe Tabellenkommentar in init_db() oben. Eine einzelne, generische
# Pruef-/Aufzeichnungsfunktion wird an allen betroffenen Endpunkten
# (Login, Registrierung, Resend-Verification, Passwortaenderung,
# Dashboard-Login) mit jeweils eigenem Schluessel/Limit/Fenster verwendet.


def echte_client_ip(request: Request) -> str:
    """Ermittelt die tatsaechliche Client-IP sicher hinter dem geplanten
    Render-Reverse-Proxy (ein einzelner Render Web Service, siehe
    Hosting-Architektur-Pruefung) - X-Forwarded-For NIEMALS blind von vorn
    uebernehmen, da ein Client diesen Header selbst beliebig mitschicken kann!
    Render selbst haengt die tatsaechlich bei IHM ankommende Verbindungs-IP
    als LETZTEN (rechtesten) Eintrag an den Header an - alles links davon kann
    vom Client frei erfunden sein. Nur der letzte Eintrag ist deshalb
    vertrauenswuerdig. Steht spaeter zusaetzlich noch ein weiterer Proxy/CDN
    vor Render, muss diese Funktion entsprechend angepasst werden (dann waere
    der echte Client-Eintrag nicht mehr der letzte, sondern der vorletzte usw.).

    Ohne X-Forwarded-For-Header (z.B. lokale Entwicklung, direkter
    Uvicorn-Zugriff ohne Proxy davor) wird auf request.client.host
    zurueckgefallen."""
    xff = request.headers.get("x-forwarded-for")
    if xff:
        teile = [t.strip() for t in xff.split(",") if t.strip()]
        if teile:
            return teile[-1]
    client = request.client
    return client.host if client else "unbekannt"


def rate_limit_pruefen(schluessel: str, max_versuche: int, fenster: timedelta) -> None:
    """Wirft HTTPException(429), wenn fuer 'schluessel' bereits 'max_versuche'
    oder mehr Ereignisse innerhalb von 'fenster' aufgezeichnet wurden - sonst
    passiert nichts (kein Fehler, kein Seiteneffekt). Raeumt dabei beilaeufig
    abgelaufene Ereignisse DESSELBEN Schluessels auf, damit die Tabelle nicht
    unbegrenzt waechst (kein separater Cron-Job noetig)."""
    conn = get_db()
    jetzt = datetime.now(timezone.utc)
    fenster_beginn = (jetzt - fenster).isoformat()

    # Aufraeumen: fuer DIESEN Schluessel abgelaufene Ereignisse koennen weg.
    conn.execute(
        "DELETE FROM rate_limit_ereignisse WHERE schluessel = ? AND zeitpunkt < ?",
        (schluessel, fenster_beginn),
    )
    anzahl = conn.execute(
        "SELECT COUNT(*) c FROM rate_limit_ereignisse WHERE schluessel = ? AND zeitpunkt >= ?",
        (schluessel, fenster_beginn),
    ).fetchone()["c"]
    conn.commit()
    conn.close()

    if anzahl >= max_versuche:
        raise HTTPException(
            status_code=429,
            detail="Zu viele Versuche. Bitte warte einen Moment und versuche es dann erneut.",
            headers={"Retry-After": str(int(fenster.total_seconds()))},
        )


def rate_limit_ereignis_aufzeichnen(schluessel: str) -> None:
    """Zeichnet ein einzelnes Ereignis (z.B. einen fehlgeschlagenen Versuch)
    fuer 'schluessel' mit aktuellem Zeitstempel auf."""
    conn = get_db()
    conn.execute(
        "INSERT INTO rate_limit_ereignisse (schluessel, zeitpunkt) VALUES (?, ?)",
        (schluessel, datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()


# ---- Konkrete Limits je Endpunkt ----
# Bewusst grosszuegig genug, dass normale Kunden (ein paar Vertipper, ein
# Geraetewechsel, ein erneuter Registrierungsversuch) NIE ausgesperrt werden,
# aber eng genug, um automatisierten Brute-Force/Spam spuerbar zu bremsen.
# Login: getrennt nach IP (viele verschiedene Konten von einer IP aus) UND nach
# E-Mail (ein Konto von vielen IPs aus) - nur fehlgeschlagene Versuche zaehlen,
# ein erfolgreicher Login belastet das Limit nie.
LOGIN_RATE_LIMIT_IP_MAX = 20
LOGIN_RATE_LIMIT_IP_FENSTER = timedelta(minutes=15)
LOGIN_RATE_LIMIT_EMAIL_MAX = 7
LOGIN_RATE_LIMIT_EMAIL_FENSTER = timedelta(minutes=15)

# Registrierung: reiner Spam-/Massen-Schutz nach IP, zaehlt jeden Versuch.
REGISTER_RATE_LIMIT_IP_MAX = 8
REGISTER_RATE_LIMIT_IP_FENSTER = timedelta(minutes=30)

# Resend-Verification: zusaetzlich zur bestehenden, unveraenderten 60-Sekunden-
# Sperre pro Konto (RESEND_VERIFIKATION_SPERRE) noch ein IP-Limit, das VOR
# dieser bestehenden Logik greift - verhindert, dass eine IP viele
# verschiedene (auch nicht existierende) E-Mail-Adressen durchprobiert, ohne
# die bestehende kontobezogene Sperre zu beruehren.
RESEND_RATE_LIMIT_IP_MAX = 10
RESEND_RATE_LIMIT_IP_FENSTER = timedelta(minutes=15)

# Passwortaenderung: nach Konto (kunde_id), da der Endpunkt ohnehin nur
# eingeloggt erreichbar ist - zaehlt jeden Versuch (Spam-Schutz UND bremst
# nebenbei das Erraten des aktuellen Passworts einer gekaperten Session).
PASSWORT_AENDERN_RATE_LIMIT_MAX = 6
PASSWORT_AENDERN_RATE_LIMIT_FENSTER = timedelta(minutes=15)

# Dashboard-Login: nur EIN gemeinsames Konto schuetzt die komplette
# Kuechen-Oberflaeche - striktes IP-Limit, zaehlt nur fehlgeschlagene Versuche
# (siehe Kommentar in pruefe_dashboard_login()).
DASHBOARD_LOGIN_RATE_LIMIT_MAX = 10
DASHBOARD_LOGIN_RATE_LIMIT_FENSTER = timedelta(minutes=15)

# Oeffentliche Statusabfrage (/status/{token}, Security-Fix #3): grosszuegig
# genug, dass ein einzelner Kunde seine eigene Bestellung beliebig oft
# nachladen kann (verfolgen.html pollt alle 8s, success.html sogar noch
# haeufiger mit Backoff) - gezaehlt werden ausschliesslich nicht existierende
# Tokens (echtes Durchprobieren), nie ein gueltiger, nur noch unbezahlter
# Token. Die eigentliche Absicherung ist ohnehin die Tokenlaenge (256 Bit);
# dieses Limit ist zusaetzliche Haertung.
STATUS_RATE_LIMIT_IP_MAX = 30
STATUS_RATE_LIMIT_IP_FENSTER = timedelta(minutes=15)


def neue_bestellungs_id() -> str:
    return uuid.uuid4().hex[:8]


def neue_tracking_token() -> str:
    """Kryptografisch zufaelliger Tracking-Token fuer die OEFFENTLICHE
    Bestellverfolgung (Security-Fix #3). secrets.token_urlsafe(32) liefert 256
    Bit Entropie (deutlich mehr als die geforderten mindestens 128 Bit) und ist
    voellig unabhaengig von der kurzen order_id - enthaelt keinerlei
    Kundendaten und ist aus keinem anderen Wert ableitbar."""
    return secrets.token_urlsafe(32)


def jetzt_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def bestellung_speichern(bestellung: "Bestellung", status: str, kunde_id: int, order_id: str, tracking_token: str, rabatt_info: Optional[dict] = None) -> str:
    # kunde_id ist seit der Konto-Pflicht (Schritt 5) bei jeder neuen Bestellung
    # verpflichtend und stammt ausschließlich aus der serverseitig geprüften Session
    # der aufrufenden Endpunkte (/bestellen, /checkout-session) - niemals vom Client.
    #
    # order_id wird seit dem Online-Rabatt/Treuebonus-System (ersetzt den
    # bisherigen Neukundenrabatt) bereits VOR diesem Aufruf von den Endpunkten
    # erzeugt und an berechne_bestellung() durchgereicht, weil eine evtl.
    # Treuebonus-Reservierung (siehe treue_bonus_reservieren()) schon dort,
    # atomar an diese order_id gebunden, angelegt werden muss - zu diesem
    # Zeitpunkt existiert die Bestellzeile selbst noch nicht.
    #
    # rabatt_info ist entweder None (kein eingeloggter Kunde - sollte durch die
    # Login-Pflicht nie vorkommen) oder {"online_betrag": x, "treue_betrag": y,
    # "treue_gewaehrt": bool} aus berechne_bestellung(). bestellung.gesamt
    # enthält an dieser Stelle bereits die rabattierte Endsumme.
    online_betrag = rabatt_info["online_betrag"] if rabatt_info else 0.0
    treue_betrag = rabatt_info["treue_betrag"] if rabatt_info else 0.0
    gesamt_rabatt = round(online_betrag + treue_betrag, 2)
    rabatt_typ = None
    if rabatt_info:
        rabatt_typ = "online+treue" if treue_betrag > 0 else "online"

    conn = get_db()
    conn.execute(
        """INSERT INTO bestellungen
           (id, erstellt_um, name, telefon, adresse, hinweis, artikel_json, gesamt, zahlung, status, bestellart, email, kunde_id, rabatt_typ, rabatt_betrag, online_rabatt_betrag, treue_rabatt_betrag, tracking_token)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            order_id,
            jetzt_iso(),
            bestellung.name,
            bestellung.telefon,
            bestellung.adresse or "",
            bestellung.hinweis or "",
            json.dumps([a.dict() for a in bestellung.artikel], ensure_ascii=False),
            bestellung.gesamt,
            bestellung.zahlung or "bar",
            status,
            bestellung.bestellart or "lieferung",
            bestellung.email or "",
            kunde_id,
            rabatt_typ,
            gesamt_rabatt,
            online_betrag,
            treue_betrag,
            tracking_token,
        ),
    )
    conn.commit()
    conn.close()

    # Anders als der bisherige Neukundenrabatt wird der Treuezähler bewusst NICHT
    # hier (auch nicht bei Barzahlung) erhöht: Das neue System zählt eine
    # Bestellung ausschließlich beim tatsächlichen Erreichen von 'fertig' (siehe
    # treue_ereignis_eintragen(), aufgerufen aus
    # /dashboard/api/bestellungen/{order_id}/fertig) - für Bar- und
    # Stripe-Bestellungen identisch, weil beide am Ende durch denselben
    # Dashboard-Workflow laufen.
    return order_id


def pruefe_kunden_login(request: Request) -> sqlite3.Row:
    """Zentrale Dependency: ermittelt den eingeloggten Kunden AUSSCHLIESSLICH aus dem
    Session-Cookie (nie aus einem vom Client mitgeschickten Feld wie kunde_id). Liest
    das Cookie, prüft die Session in SQLite inkl. Ablaufzeit und lädt den Kunden. Bei
    fehlendem, ungültigem oder abgelaufenem Cookie wird sauber mit 401 abgelehnt.

    Steht bewusst hier, weit oben in der Datei (statt bei den übrigen /auth/*-
    Endpunkten weiter unten): sie wird bereits von /bestellen und /checkout-session
    als Depends(...)-Default verwendet, und Python löst Default-Argumente beim
    Einlesen der Datei aus - der Name muss zu diesem Zeitpunkt also schon existieren."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=401, detail="Nicht eingeloggt.")

    conn = get_db()
    session_zeile = conn.execute("SELECT * FROM sessions WHERE token = ?", (token,)).fetchone()
    if session_zeile is None:
        conn.close()
        raise HTTPException(status_code=401, detail="Ungültige oder abgelaufene Session.")

    ablauf = datetime.fromisoformat(session_zeile["laeuft_ab_um"])
    if datetime.now(timezone.utc) > ablauf:
        conn.close()
        raise HTTPException(status_code=401, detail="Ungültige oder abgelaufene Session.")

    kunde = conn.execute("SELECT * FROM kunden WHERE id = ?", (session_zeile["kunde_id"],)).fetchone()
    conn.close()
    if kunde is None:
        raise HTTPException(status_code=401, detail="Ungültige oder abgelaufene Session.")
    # Zweite, unabhängige Absicherung: konto_account_loeschen() beendet beim Löschen
    # bereits alle Sessions dieses Kunden, sodass dieser Fall normalerweise gar nicht
    # erst eintritt - dieser Check schützt nur zusätzlich für den unwahrscheinlichen
    # Fall einer noch nicht abgelaufenen, aber eigentlich schon ungültigen Session.
    if kunde["geloescht_um"]:
        raise HTTPException(status_code=401, detail="Ungültige oder abgelaufene Session.")

    return kunde


class Artikel(BaseModel):
    name: str
    preis: float

class Bestellung(BaseModel):
    name: str
    telefon: str
    email: str
    # Bei Abholung wird keine Lieferadresse benötigt, deshalb optional.
    adresse: Optional[str] = ""
    hinweis: Optional[str] = ""
    artikel: List[Artikel]
    gesamt: float
    zahlung: Optional[str] = "bar"
    # "lieferung" oder "abholung"
    bestellart: Optional[str] = "lieferung"


class EtaEingabe(BaseModel):
    eta_minuten: int


class KontoRegistrierung(BaseModel):
    vorname: str
    nachname: str
    email: str
    passwort: str


EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Telefonnummern: Ziffern, +, -, /, Klammern, Leerzeichen, max. 30 Zeichen (deckt
# normale deutsche Rufnummern inkl. Vorwahl/Leerzeichen/+49 ab). Zentral an einer
# Stelle definiert und sowohl von /konto/profil als auch von /bestellen und
# /checkout-session verwendet (Security-Fix #4, Security-Audit Schritt 2/12),
# damit Kundenkonto und Bestellung konsistent validieren.
TELEFON_REGEX = re.compile(r"^[0-9+\-/()\s]{0,30}$")

# Security-Fix #4 (Security-Audit Schritt 2/12): zentrale Laengenlimits fuer vom
# Kunden frei eingebbare Textfelder. Reine Defense-in-Depth gegen Daten-/Logspam
# und unvernueftig grosse Eingaben - keine neue Geschaeftslogik, keine neuen
# Pflichtfelder, keine neuen Zeichenverbote. Grosszuegig gewaehlt, damit normale
# Eingaben (auch mit Umlauten/Apostroph/Bindestrich usw.) nie faelschlich
# abgelehnt werden.
NAME_MAX_LAENGE = 80
EMAIL_MAX_LAENGE = 254
ADRESSE_MAX_LAENGE = 300
HINWEIS_MAX_LAENGE = 500
ADRESSFELD_MAX_LAENGE = 150
HAUSNUMMER_MAX_LAENGE = 20
PLZ_MAX_LAENGE = 12
ORT_MAX_LAENGE = 100


def bestellart_fehler(bestellung: "Bestellung") -> Optional[str]:
    """Prüft, ob Bestellart, Adresse und E-Mail zusammenpassen. Gibt eine
    Fehlermeldung zurück, oder None wenn alles in Ordnung ist."""
    if bestellung.bestellart not in ("lieferung", "abholung"):
        return "Ungültige Bestellart."
    if bestellung.bestellart == "lieferung" and not (bestellung.adresse or "").strip():
        return "Für eine Lieferung wird eine Adresse benötigt."
    if not EMAIL_REGEX.match((bestellung.email or "").strip()):
        return "Bitte gib eine gültige E-Mail-Adresse an."
    return None


def bestelldaten_validieren(bestellung: "Bestellung") -> Optional[str]:
    """Security-Fix #4 (Security-Audit Schritt 2/12): trimmt und validiert
    telefon/adresse/hinweis zentral fuer /bestellen und /checkout-session -
    identische Regeln fuer Bar- und Stripe-Pfad, da beide Endpunkte diese
    Funktion vor berechne_bestellung() aufrufen. Mutiert bestellung in-place
    (getrimmte Werte), analog zu name/email, die die beiden Endpunkte bereits
    serverseitig setzen. Gibt eine Fehlermeldung zurueck, oder None wenn alles
    in Ordnung ist.

    HTML wird hier bewusst NICHT entfernt oder "bereinigt" - das waere reine
    Kosmetik ohne Sicherheitsgewinn, da die Darstellung bereits an anderer
    Stelle sicher escaped wird (siehe Security-Fix #1, dashboard.html). Hier
    geht es ausschliesslich um Validitaet/Groesse, nicht um Inhalt - normale
    Sonderzeichen/Unicode (Umlaute, Apostroph, Bindestrich usw.) bleiben also
    uneingeschraenkt erlaubt. Die bestehende Nominatim-/Liefergebiets-Pruefung
    der Adresse (liefergebiet_bestimmen(), siehe berechne_bestellung()) bleibt
    unveraendert massgeblich - diese Funktion laeuft lediglich VOR ihr."""
    telefon = (bestellung.telefon or "").strip()
    # Schritt 7/12: eine komplett leere Telefonnummer wurde bisher akzeptiert, da
    # TELEFON_REGEX auch 0 Zeichen erlaubt (nur das Frontend-Formular erzwingt das
    # Feld clientseitig). Auf Wunsch jetzt als Pflichtfeld auch serverseitig
    # durchgesetzt - eigene Fehlermeldung, damit sie sich von einer ungueltigen
    # Formatierung unterscheidet.
    if not telefon:
        return "Bitte gib eine Telefonnummer an."
    if not TELEFON_REGEX.match(telefon):
        return "Bitte gib eine gültige Telefonnummer an."
    bestellung.telefon = telefon

    adresse = (bestellung.adresse or "").strip()
    if len(adresse) > ADRESSE_MAX_LAENGE:
        return "Die Adresse ist zu lang."
    bestellung.adresse = adresse

    hinweis = (bestellung.hinweis or "").strip()
    if len(hinweis) > HINWEIS_MAX_LAENGE:
        return "Der Hinweis ist zu lang."
    bestellung.hinweis = hinweis

    return None


# ===== TEST-MODUS (NUR FÜR DIE LOKALE ENTWICKLUNG/TESTS - NIEMALS FÜR DEN
# ECHTEN BETRIEB!) =====
# Wenn True: die Öffnungszeiten-Prüfung unten wird komplett übersprungen,
# Bestellungen sind dann rund um die Uhr möglich, unabhängig von den echten
# OEFFNUNGSZEITEN. Alle anderen Prüfungen (Preise, Adresse/Liefergebiet,
# E-Mail usw.) und der gesamte übrige Bestellablauf sind davon NICHT
# betroffen und bleiben exakt wie gehabt.
#
# ==> Zum Zurückstellen nach dem Testen einfach die Zeile unten wieder auf
#     TEST_MODUS = False setzen und main.py neu starten. <==
TEST_MODUS = True

if TEST_MODUS:
    print("=" * 70)
    print("⚠️  TEST_MODUS ist AKTIV - Öffnungszeiten-Prüfung ist AUSGESCHALTET!")
    print("    Bestellungen sind gerade rund um die Uhr möglich.")
    print("    NIEMALS so im echten Betrieb laufen lassen.")
    print("    Abschalten: TEST_MODUS = False in backend/main.py.")
    print("=" * 70)


# ===== ÖFFNUNGSZEITEN (einzige Quelle der Wahrheit für die ganze Anwendung) =====
# Wird sowohl serverseitig (Bestellungen ablehnen) als auch für die Anzeige im
# Frontend über /oeffnungszeiten verwendet - so steht die Konfiguration nur
# an dieser einen Stelle.
# 0 = Montag ... 6 = Sonntag. None = Ruhetag. Zeiten als "HH:MM".
OEFFNUNGSZEITEN = {
    0: None,                # Montag: Ruhetag
    1: ("12:00", "21:00"),  # Dienstag
    2: ("12:00", "21:00"),  # Mittwoch
    3: ("12:00", "21:00"),  # Donnerstag
    4: ("12:00", "21:00"),  # Freitag
    5: ("12:00", "21:00"),  # Samstag
    6: ("12:00", "21:00"),  # Sonntag
}
BERLIN_TZ = ZoneInfo("Europe/Berlin")


def oeffnungszeiten_text() -> str:
    return "Dienstag bis Sonntag, 12:00–21:00 Uhr. Montags Ruhetag."


def ist_geoeffnet(zeitpunkt: Optional[datetime] = None) -> bool:
    if TEST_MODUS:
        # Einzige Stelle, an der TEST_MODUS wirkt: sowohl die serverseitige
        # Prüfung (pruefe_oeffnungszeiten -> berechne_bestellung) als auch die
        # Anzeige im Frontend (/oeffnungszeiten, sperrt sonst den Bestellen-
        # Button) laufen über diese eine Funktion - deshalb reicht der Bypass
        # genau hier aus, alles andere bleibt unverändert.
        return True
    zeitpunkt = zeitpunkt or datetime.now(BERLIN_TZ)
    zeiten = OEFFNUNGSZEITEN.get(zeitpunkt.weekday())
    if zeiten is None:
        return False
    start_std, start_min = (int(x) for x in zeiten[0].split(":"))
    ende_std, ende_min = (int(x) for x in zeiten[1].split(":"))
    start = zeitpunkt.replace(hour=start_std, minute=start_min, second=0, microsecond=0)
    ende = zeitpunkt.replace(hour=ende_std, minute=ende_min, second=0, microsecond=0)
    return start <= zeitpunkt <= ende


def pruefe_oeffnungszeiten() -> Optional[str]:
    if not ist_geoeffnet():
        return f"Wir haben aktuell geschlossen. Öffnungszeiten: {oeffnungszeiten_text()}"
    return None


@app.get("/oeffnungszeiten")
def oeffnungszeiten_status():
    geoeffnet = ist_geoeffnet()
    return {
        "geoeffnet": geoeffnet,
        "text": "Aktuell geöffnet." if geoeffnet else f"Wir haben aktuell geschlossen. Öffnungszeiten: {oeffnungszeiten_text()}",
    }


# ===== LIEFERGEBIET & ADRESSPRÜFUNG =====
# Die Zone (und damit Lieferkosten/Mindestbestellwert) wird automatisch anhand
# der Adresse bestimmt - niemals vom Kunden ausgewählt, und dem Kunden auch
# nie als "Innerorts"/"Außerorts" angezeigt.
RESTAURANT_LAT = 51.7089
RESTAURANT_LON = 7.3753
MAX_LIEFERRADIUS_KM = 7.5

LIEFERZONEN = {
    "olfen":     {"mindest": 20.0, "kosten": 1.0},
    "erweitert": {"mindest": 35.0, "kosten": 2.5},
}


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    from math import radians, sin, cos, asin, sqrt
    R = 6371
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    return R * 2 * asin(sqrt(a))


def geocodiere_adresse(adresse_text: str):
    """Fragt die Adresse serverseitig bei OpenStreetMap/Nominatim ab -
    unabhängig davon, was das Frontend behauptet. So wird sichergestellt,
    dass die Adresse wirklich existiert (eine erfundene Adresse wie
    "Kackwurst" liefert hier keinen Treffer) und niemand der Anfrage vom
    Browser aus vertraut werden muss."""
    adresse_text = (adresse_text or "").strip()
    if not adresse_text:
        return None
    try:
        res = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={
                "format": "json",
                "q": adresse_text,
                "countrycodes": "de",
                "limit": 1,
                "addressdetails": 1,
            },
            headers={"User-Agent": "PizzeriaPinocchioBestellsystem/1.0 (abbas.m@aol.de)"},
            timeout=6,
        )
        daten = res.json()
    except Exception as e:
        print("Geokodierung fehlgeschlagen:", e)
        return None

    if not daten:
        return None

    treffer = daten[0]
    addr = treffer.get("address", {})
    try:
        return {
            "lat": float(treffer["lat"]),
            "lon": float(treffer["lon"]),
            "ort": addr.get("city") or addr.get("town") or addr.get("village") or addr.get("municipality") or "",
            "plz": addr.get("postcode") or "",
        }
    except (KeyError, ValueError):
        return None


def liefergebiet_bestimmen(adresse_text: str) -> Optional[str]:
    """Prüft die Adresse serverseitig und bestimmt automatisch die Lieferzone.
    Gibt None zurück, wenn die Adresse nicht auffindbar ist oder außerhalb
    unseres Liefergebiets liegt (genaue Radius-/Zonenlogik kann später
    verfeinert werden - hier zählt vor allem: echte, geokodierbare Adresse
    innerhalb des Radius)."""
    geo = geocodiere_adresse(adresse_text)
    if geo is None:
        return None
    distanz = haversine_km(RESTAURANT_LAT, RESTAURANT_LON, geo["lat"], geo["lon"])
    if distanz > MAX_LIEFERRADIUS_KM:
        return None
    ist_olfen = geo["plz"] == "59399" or "olfen" in geo["ort"].lower()
    return "olfen" if ist_olfen else "erweitert"


def berechne_bestellung(bestellung: "Bestellung", kunde: Optional[sqlite3.Row] = None, order_id: Optional[str] = None):
    """Zentrale Prüfung für /bestellen und /checkout-session: Öffnungszeiten,
    Bestellart/Adresse/E-Mail, Artikelpreise und - bei Lieferung - serverseitig
    bestimmte Lieferzone samt Lieferkosten/Mindestbestellwert. Gibt
    (finale_artikel, endsumme, fehler, rabatt_info) zurück; fehler ist None, wenn
    alles in Ordnung ist. rabatt_info ist None (kein eingeloggter Kunde) oder
    {"online_betrag": x, "treue_betrag": y, "treue_gewaehrt": bool} - Online-Rabatt
    und Treuebonus (ersetzen seit dem 06.10. den bisherigen Neukundenrabatt),
    ausschließlich hier serverseitig ermittelt, niemals aus einem vom Client
    mitgeschickten Wert übernommen. kunde ist optional, damit diese Funktion
    (z. B. für zukünftige interne Zwecke) auch ohne Rabattprüfung aufrufbar bleibt.
    order_id muss gesetzt sein, sobald kunde gesetzt ist: eine evtl.
    Treuebonus-Reservierung wird hier atomar an genau diese order_id gebunden
    (siehe treue_bonus_reservieren()) - die aufrufenden Endpunkte erzeugen die
    order_id deshalb VOR diesem Aufruf, nicht erst in bestellung_speichern()."""
    fehler = pruefe_oeffnungszeiten()
    if fehler:
        return None, None, fehler, None

    fehler = bestellart_fehler(bestellung)
    if fehler:
        return None, None, fehler, None

    # Schritt 7/12: ein leerer Warenkorb wurde bisher klaglos akzeptiert (Preissumme
    # einer leeren Liste ist 0.0, passt zum mitgeschickten gesamt=0) - echter Fehler,
    # hier gefunden und behoben. Keine neue Geschaeftslogik, nur die fehlende
    # Mindestvoraussetzung "mindestens ein Artikel" nachgetragen.
    if not bestellung.artikel:
        return None, None, "Der Warenkorb ist leer.", None

    artikel_summe = 0.0
    for artikel in bestellung.artikel:
        if artikel.name not in PREISE:
            return None, None, "Unbekannter Artikel!", None
        artikel_summe += PREISE[artikel.name]
    artikel_summe = round(artikel_summe, 2)

    if round(bestellung.gesamt, 2) != artikel_summe:
        return None, None, "Preis stimmt nicht!", None

    finale_artikel = list(bestellung.artikel)
    lieferkosten = 0.0

    if bestellung.bestellart == "lieferung":
        zone = liefergebiet_bestimmen(bestellung.adresse)
        if zone is None:
            return None, None, (
                "Diese Adresse konnte nicht bestätigt werden oder liegt außerhalb "
                "unseres Liefergebiets. Bitte wähle eine Adresse aus den Vorschlägen aus."
            ), None
        zonendaten = LIEFERZONEN[zone]
        if artikel_summe < zonendaten["mindest"]:
            mindest_text = f"{zonendaten['mindest']:.2f}".replace(".", ",")
            return None, None, f"Mindestbestellwert für deine Adresse: {mindest_text} €", None
        lieferkosten = zonendaten["kosten"]
        finale_artikel.append(Artikel(name="Lieferkosten", preis=lieferkosten))

    endsumme = round(artikel_summe + lieferkosten, 2)

    # ===== Online-Rabatt + Treuebonus (ersetzt den bisherigen Neukundenrabatt) =====
    # Online-Rabatt: 10% auf den gesamten Warenwert (artikel_summe) inkl. Getränke
    # und Extras, aber OHNE Lieferkosten (die stecken ausschließlich in
    # finale_artikel, nie in artikel_summe) - unconditional, kein Mindestbestellwert,
    # gilt für jede eingeloggte Bestellung.
    # Treuebonus: zusätzliche 10%, ebenfalls auf artikel_summe (nicht auf den schon
    # reduzierten Betrag), bei jeder 5. qualifizierenden Bestellung. Qualifizierend
    # heißt: mindestens ein echtes Gericht (ist_rabattfaehiges_gericht()) - reine
    # Getränke-/Extra-Bestellungen bekommen den Online-Rabatt, aber nie den Bonus.
    rabatt_info = None
    if kunde is not None:
        online_rabatt_betrag = round(artikel_summe * ONLINE_RABATT_PROZENT, 2)

        treue_qualifizierend = any(
            a.name in PREISE and ist_rabattfaehiges_gericht(a.name) for a in bestellung.artikel
        )
        treue_gewaehrt = False
        treue_bonus_betrag = 0.0
        if treue_qualifizierend and order_id is not None:
            treue_gewaehrt = treue_bonus_reservieren(order_id, kunde["id"], kunde["treue_zaehler"])
            if treue_gewaehrt:
                treue_bonus_betrag = round(artikel_summe * TREUE_BONUS_PROZENT, 2)

        gesamt_rabatt = round(online_rabatt_betrag + treue_bonus_betrag, 2)
        endsumme = round(endsumme - gesamt_rabatt, 2)
        rabatt_info = {
            "online_betrag": online_rabatt_betrag,
            "treue_betrag": treue_bonus_betrag,
            "treue_gewaehrt": treue_gewaehrt,
        }

    return finale_artikel, endsumme, None, rabatt_info


# ===== E-MAIL-VERSAND =====
def sende_email(empfaenger: str, betreff: str, text: str) -> None:
    """Verschickt eine transaktionale E-Mail über die Brevo-API. Ein
    fehlgeschlagener Versand wird nur geloggt - eine Bestellung darf daran nie
    scheitern. Der API-Key kommt ausschließlich aus der Server-.env."""
    if not empfaenger:
        return
    if not BREVO_API_KEY or not MAIL_ABSENDER_ADRESSE:
        print("E-Mail nicht gesendet (BREVO_API_KEY/MAIL_ABSENDER_ADRESSE fehlt in .env):", betreff)
        return
    try:
        antwort = requests.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={
                "api-key": BREVO_API_KEY,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json={
                "sender": {"name": MAIL_ABSENDER_NAME, "email": MAIL_ABSENDER_ADRESSE},
                "to": [{"email": empfaenger}],
                "subject": betreff,
                "textContent": text,
            },
            timeout=8,
        )
        # requests wirft bei einem HTTP-Fehlerstatus (4xx/5xx, z.B. ungültiger
        # API-Key, nicht verifizierter Absender, Rate-Limit) von sich aus KEINE
        # Exception - ohne diesen Check wurde eine von Brevo abgelehnte E-Mail
        # bisher wie ein erfolgreicher Versand behandelt.
        antwort.raise_for_status()
    except Exception as e:
        print("E-Mail-Versand fehlgeschlagen:", e)


def artikel_text_liste(artikel_liste) -> str:
    zeilen = []
    for a in artikel_liste:
        name = a["name"] if isinstance(a, dict) else a.name
        preis = a["preis"] if isinstance(a, dict) else a.preis
        preis_text = f"{preis:.2f}".replace(".", ",")
        zeilen.append(f"  - {name}: {preis_text} €")
    return "\n".join(zeilen)


def sende_bestellbestaetigung(empfaenger_email: str, name: str, order_id: str, bestellart: str, artikel_liste, gesamt: float, tracking_token: str) -> None:
    # order_id bleibt die sichtbare Bestellnummer (Betreff, "Bestellnummer:"-Zeile) -
    # der oeffentliche Tracking-Link verwendet seit Security-Fix #3 ausschliesslich
    # den separaten, nicht erratbaren tracking_token (siehe /status/{token}).
    bestellart_text = "Abholung" if bestellart == "abholung" else "Lieferung"
    gesamt_text = f"{gesamt:.2f}".replace(".", ",")
    betreff = f"Deine Bestellung bei Pizzeria Pinocchio (#{order_id})"
    text = (
        f"Hallo {name},\n\n"
        f"vielen Dank für deine Bestellung bei Pizzeria Pinocchio!\n\n"
        f"Bestellnummer: {order_id}\n"
        f"Bestellart: {bestellart_text}\n\n"
        f"Deine Artikel:\n{artikel_text_liste(artikel_liste)}\n\n"
        f"Gesamt: {gesamt_text} €\n\n"
        f"Wir bestätigen dir die voraussichtliche {'Abholzeit' if bestellart == 'abholung' else 'Lieferzeit'} "
        f"in Kürze per E-Mail. Du kannst deine Bestellung außerdem jederzeit hier verfolgen:\n"
        f"{SITE_URL}/verfolgen.html?token={tracking_token}\n\n"
        f"Bei Fragen erreichst du uns unter 02595 7688.\n\n"
        f"Pizzeria Pinocchio"
    )
    sende_email(empfaenger_email, betreff, text)


def sende_eta_bestaetigung(empfaenger_email: str, name: str, order_id: str, bestellart: str, eta_minuten: int, fertig_um: datetime, tracking_token: str) -> None:
    """Schickt die zweite Bestätigungsmail, sobald das Restaurant die Zeit
    gesetzt hat. Der Haupttext folgt exakt dem vorgegebenen Wortlaut. order_id
    bleibt die sichtbare Bestellnummer im Betreff; der Tracking-Link verwendet
    seit Security-Fix #3 ausschliesslich den separaten tracking_token."""
    ist_abholung = bestellart == "abholung"
    uhrzeit_text = fertig_um.strftime("%H:%M")
    if ist_abholung:
        haupttext = (
            f"Ihre Bestellung wurde bestätigt. Voraussichtlich abholbereit in ca. "
            f"{eta_minuten} Minuten. Voraussichtlich abholbereit gegen {uhrzeit_text} Uhr."
        )
    else:
        haupttext = (
            f"Ihre Bestellung wurde bestätigt. Voraussichtliche Lieferzeit: ca. "
            f"{eta_minuten} Minuten. Voraussichtliche Lieferung gegen {uhrzeit_text} Uhr."
        )
    betreff = f"Deine Bestellung ist bestätigt (#{order_id})"
    text = (
        f"Hallo {name},\n\n"
        f"{haupttext}\n\n"
        f"Du kannst den Status auch jederzeit hier verfolgen:\n"
        f"{SITE_URL}/verfolgen.html?token={tracking_token}\n\n"
        f"Bei Fragen erreichst du uns unter 02595 7688.\n\n"
        f"Pizzeria Pinocchio"
    )
    sende_email(empfaenger_email, betreff, text)


@app.get("/")
def read_root():
    return {"message": "Backend läuft!"}

PREISE = {
    "Antipasti Scampi Spezial": 11.9,
    "Broccoli Roma": 12.9,
    "Bruschetta": 6.9,
    "Bruschetta con Scampi e Rucola": 11.9,
    "Caprese-Pizza (Groß)": 14.9,
    "Caprese-Pizza (Normal)": 13.9,
    "Cheeseburger-Pizza leicht scharf (Groß)": 14.9,
    "Cheeseburger-Pizza leicht scharf (Normal)": 13.9,
    "Chianti (0,75l)": 9.9,
    "Coca Cola (1,0l)": 3.9,
    "Coca Cola light (1,0l)": 3.9,
    "Döner-Pfanne": 14.9,
    "Familienpizza F1": 20.0,
    "Familienpizza F2": 24.0,
    "Familienpizza F3": 24.0,
    "Familienpizza F4": 25.0,
    "Familienpizza F5": 25.0,
    "Familienpizza F6": 30.0,
    "Fanta Orange (1,0l)": 3.9,
    "Filetto ai 4 Formaggi": 17.9,
    "Filetto di Maiale": 17.9,
    "Garnelen-Salat (Normal)": 13.9,
    "Gefüllte Tasche": 7.9,
    "Gemischter Salat (Normal)": 10.0,
    "Hähnchenfilet": 17.9,
    "Krabbenpfännchen": 11.9,
    "Käse-Tasche": 6.5,
    "Lachs-Pizza (Groß)": 14.9,
    "Lachs-Pizza (Normal)": 13.9,
    "Lambrusco (0,75l)": 9.9,
    "Lasagne": 11.5,
    "Lasagne Spezial": 13.5,
    "Lula-Pfanne extra scharf": 14.9,
    "Lunch-Pizza leicht scharf (Groß)": 14.9,
    "Lunch-Pizza leicht scharf (Normal)": 13.9,
    "Makkaroni dello Chef": 12.5,
    "Mineralwasser (0,75l)": 3.9,
    "Nudelplatte (10 Pers.)": 60.0,
    "Nudelplatte (6 Pers.)": 40.0,
    "Nudelplatte (8 Pers.)": 50.0,
    "Parmaschinken-Pizza (Groß)": 14.9,
    "Parmaschinken-Pizza (Normal)": 13.9,
    "Partypizza P1": 33.0,
    "Partypizza P2": 33.0,
    "Partypizza P3": 38.0,
    "Partypizza P4": 38.0,
    "Petti di Pollo": 17.9,
    "Pfifferling-Pizza (Groß)": 14.9,
    "Pfifferling-Pizza (Normal)": 13.9,
    "Pilzpfanne Spezial": 14.9,
    "Pinocchio-Lachssalat (Normal)": 13.9,
    "Pizza Biancaneve (Groß)": 14.9,
    "Pizza Biancaneve (Normal)": 12.9,
    "Pizza Bolognese Spezial (Groß)": 13.9,
    "Pizza Bolognese Spezial (Normal)": 12.9,
    "Pizza Broccoli (Groß)": 13.9,
    "Pizza Broccoli (Klein)": 7.0,
    "Pizza Broccoli (Normal)": 12.9,
    "Pizza Bruschetta (Groß)": 13.9,
    "Pizza Bruschetta (Normal)": 12.9,
    "Pizza Calzone gefüllt (Groß)": 12.9,
    "Pizza Calzone gefüllt (Normal)": 11.9,
    "Pizza Capricciosa (Groß)": 12.9,
    "Pizza Capricciosa (Normal)": 11.9,
    "Pizza Cipolla (Groß)": 11.0,
    "Pizza Cipolla (Klein)": 5.0,
    "Pizza Cipolla (Normal)": 9.0,
    "Pizza Döner (Groß)": 14.9,
    "Pizza Döner (Normal)": 12.9,
    "Pizza Florida (Groß)": 13.9,
    "Pizza Florida (Normal)": 12.9,
    "Pizza Frutti di Mare (Groß)": 14.9,
    "Pizza Frutti di Mare (Normal)": 13.9,
    "Pizza Fuego (Groß)": 13.9,
    "Pizza Fuego (Normal)": 11.9,
    "Pizza Funghi (Groß)": 11.0,
    "Pizza Funghi (Klein)": 5.0,
    "Pizza Funghi (Normal)": 9.0,
    "Pizza Gamberetti (Groß)": 13.9,
    "Pizza Gamberetti (Normal)": 12.9,
    "Pizza Garnelen (Groß)": 14.9,
    "Pizza Garnelen (Normal)": 12.9,
    "Pizza Gepetto (Maxi)": 14.9,
    "Pizza Gepetto (Normal)": 13.9,
    "Pizza Hawaii (Groß)": 12.9,
    "Pizza Hawaii (Klein)": 7.0,
    "Pizza Hawaii (Normal)": 11.9,
    "Pizza Inferno (Groß)": 12.9,
    "Pizza Inferno (Klein)": 7.0,
    "Pizza Inferno (Normal)": 11.9,
    "Pizza Italia (Groß)": 12.9,
    "Pizza Italia (Klein)": 7.0,
    "Pizza Italia (Normal)": 11.9,
    "Pizza Jamaica (Maxi)": 14.9,
    "Pizza Jamaica (Normal)": 13.9,
    "Pizza Lula (Maxi)": 14.9,
    "Pizza Lula (Normal)": 13.9,
    "Pizza Mafioso gefüllt (Groß)": 12.9,
    "Pizza Mafioso gefüllt (Normal)": 11.9,
    "Pizza Margherita (Groß)": 10.0,
    "Pizza Margherita (Klein)": 4.5,
    "Pizza Margherita (Normal)": 8.5,
    "Pizza Marinara (Groß)": 13.9,
    "Pizza Marinara (Normal)": 12.9,
    "Pizza Milano (Groß)": 13.9,
    "Pizza Milano (Klein)": 7.0,
    "Pizza Milano (Normal)": 12.9,
    "Pizza Mimo (Maxi)": 14.9,
    "Pizza Mimo (Normal)": 13.9,
    "Pizza Mista (Groß)": 12.9,
    "Pizza Mista (Klein)": 7.0,
    "Pizza Mista (Normal)": 11.9,
    "Pizza Mozzarella (Groß)": 12.9,
    "Pizza Mozzarella (Klein)": 7.0,
    "Pizza Mozzarella (Normal)": 11.9,
    "Pizza Muscheln (Groß)": 13.9,
    "Pizza Muscheln (Normal)": 12.9,
    "Pizza Napoletana (Groß)": 12.9,
    "Pizza Napoletana (Klein)": 7.0,
    "Pizza Napoletana (Normal)": 11.9,
    "Pizza New Dehli (Maxi)": 14.9,
    "Pizza New Dehli (Normal)": 13.9,
    "Pizza Paprica (Groß)": 11.0,
    "Pizza Paprica (Klein)": 5.0,
    "Pizza Paprica (Normal)": 9.5,
    "Pizza Patate (Maxi)": 14.9,
    "Pizza Patate (Normal)": 13.9,
    "Pizza Picante (Groß)": 12.9,
    "Pizza Picante (Klein)": 7.0,
    "Pizza Picante (Normal)": 11.9,
    "Pizza Pollo (Groß)": 14.9,
    "Pizza Pollo (Normal)": 13.9,
    "Pizza Popeye (Groß)": 13.9,
    "Pizza Popeye (Klein)": 7.0,
    "Pizza Popeye (Normal)": 12.9,
    "Pizza Popeye mit Ei (Groß)": 13.9,
    "Pizza Popeye mit Ei (Klein)": 7.0,
    "Pizza Popeye mit Ei (Normal)": 12.9,
    "Pizza Primavera (Groß)": 12.9,
    "Pizza Primavera (Klein)": 7.0,
    "Pizza Primavera (Normal)": 11.9,
    "Pizza Prosciutto (Groß)": 11.0,
    "Pizza Prosciutto (Klein)": 5.5,
    "Pizza Prosciutto (Normal)": 9.5,
    "Pizza Quattro Formaggi (Groß)": 13.9,
    "Pizza Quattro Formaggi (Normal)": 12.9,
    "Pizza Quattro Stagioni (Groß)": 12.9,
    "Pizza Quattro Stagioni (Normal)": 11.9,
    "Pizza Ramacca (Groß)": 12.9,
    "Pizza Ramacca (Klein)": 7.0,
    "Pizza Ramacca (Normal)": 11.9,
    "Pizza Rimini (Maxi)": 14.9,
    "Pizza Rimini (Normal)": 13.9,
    "Pizza Robertino (Maxi)": 14.9,
    "Pizza Robertino (Normal)": 13.9,
    "Pizza Romana (Groß)": 12.9,
    "Pizza Romana (Klein)": 7.0,
    "Pizza Romana (Normal)": 11.9,
    "Pizza Rustica (Groß)": 14.9,
    "Pizza Rustica (Normal)": 13.9,
    "Pizza Salami (Groß)": 11.0,
    "Pizza Salami (Klein)": 5.5,
    "Pizza Salami (Normal)": 9.5,
    "Pizza Salmone (Groß)": 14.9,
    "Pizza Salmone (Normal)": 13.9,
    "Pizza Scampi (Groß)": 13.9,
    "Pizza Scampi (Normal)": 12.9,
    "Pizza Scampi Spezial (Maxi)": 14.9,
    "Pizza Scampi Spezial (Normal)": 13.9,
    "Pizza Siciliana (Groß)": 12.9,
    "Pizza Siciliana (Klein)": 7.0,
    "Pizza Siciliana (Normal)": 11.0,
    "Pizza Spaghetti (Groß)": 13.9,
    "Pizza Spaghetti (Normal)": 12.9,
    "Pizza Spinaci (Groß)": 13.9,
    "Pizza Spinaci (Klein)": 7.0,
    "Pizza Spinaci (Normal)": 12.9,
    "Pizza Sucuk Hollandaise (Maxi)": 14.9,
    "Pizza Sucuk Hollandaise (Normal)": 13.9,
    "Pizza Tonnarella (Groß)": 14.9,
    "Pizza Tonnarella (Normal)": 12.9,
    "Pizza Tonno (Groß)": 11.9,
    "Pizza Tonno (Klein)": 6.5,
    "Pizza Tonno (Normal)": 10.9,
    "Pizza Tonno-Cipolla (Groß)": 12.9,
    "Pizza Tonno-Cipolla (Klein)": 7.0,
    "Pizza Tonno-Cipolla (Normal)": 11.9,
    "Pizza Tutti Frutti (Groß)": 12.9,
    "Pizza Tutti Frutti (Klein)": 7.0,
    "Pizza Tutti Frutti (Normal)": 11.9,
    "Pizza Valcone extra scharf (Groß)": 12.9,
    "Pizza Valcone extra scharf (Klein)": 7.0,
    "Pizza Valcone extra scharf (Normal)": 11.9,
    "Pizza Vegetaria (Groß)": 14.9,
    "Pizza Vegetaria (Normal)": 12.9,
    "Pizza Venezia gefüllt (Maxi)": 14.9,
    "Pizza Venezia gefüllt (Normal)": 13.9,
    "Pizza Vesuvio (Groß)": 12.9,
    "Pizza Vesuvio (Normal)": 11.9,
    "Pizza della Casa (Groß)": 13.9,
    "Pizza della Casa (Normal)": 12.9,
    "Pizza nach Art des Hauses (Groß)": 14.9,
    "Pizza nach Art des Hauses (Normal)": 13.9,
    "Butter": 1.0,
    "Soße": 1.5,
    "Oliven": 3.9,
    "Peperoni": 3.9,
    "Schafskäse": 3.9,
    "Pizzabrot": 3.9,
    "Pizzabrötchen mit Soße": 3.5,
    "Pizzabrötchen mit Butter": 3.5,
    "Pizzabrötchen Döner gefüllt": 7.9,
    "Pizzabrötchen Käse gefüllt": 6.5,
    "Pizzabrötchen Rucola gefüllt": 7.5,
    "Pizzabrötchen Salami gefüllt": 7.5,
    "Pizzabrötchen Schinken gefüllt": 7.5,
    "Pizzabrötchen Spinat gefüllt": 7.5,
    "Pizzabrötchen Sucuk gefüllt": 7.9,
    "Pizzabrötchen Tonno gefüllt": 7.5,
    "Pollo Picante scharf": 17.9,
    "Pollo al Pepe": 17.9,
    "Pollo all Aglio": 17.9,
    "Pollo alla Griglia": 17.9,
    "Pollo della Casa": 17.9,
    "Puten-Pfanne": 14.9,
    "Putengeschnetzeltes Currysauce": 13.9,
    "Putengeschnetzeltes mit Pilzen": 13.9,
    "Putengeschnetzeltes mit Pilzen, Tomaten...": 13.9,
    "Rafaello-Pfanne": 14.9,
    "Rigatoni Bolognese": 9.0,
    "Rigatoni Carbonara": 11.9,
    "Rigatoni Cortoccio": 12.5,
    "Rigatoni Italia": 13.5,
    "Rigatoni ai Funghi": 13.5,
    "Rigatoni ai Quattro Formaggi": 13.5,
    "Rigatoni al Forno": 11.9,
    "Rigatoni alla Napoletana": 9.0,
    "Rigatoni alla Panna": 9.5,
    "Rigatoni alla Vegetaria": 11.5,
    "Rigatoni nach Art des Hauses": 12.5,
    "Rollo Atlanta gefüllt": 14.5,
    "Rollo Dallas gefüllt": 13.5,
    "Rollo Florida gefüllt": 14.5,
    "Rollo Lula gefüllt": 14.5,
    "Rollo Mimo gefüllt": 14.5,
    "Rollo Phönix gefüllt": 13.5,
    "Rollo alla Chili gefüllt": 14.5,
    "Rollo alla Hawaii gefüllt": 14.5,
    "Rollo alla Marinara gefüllt": 14.5,
    "Rollo alla Mexicana gefüllt": 14.5,
    "Rollo alla Peppino Spezial gefüllt": 14.5,
    "Rollo alla Pino gefüllt": 13.5,
    "Rollo alla Popeye gefüllt": 14.5,
    "Rollo con Pollo gefüllt": 14.5,
    "Rucola-Salat (Normal)": 12.9,
    "Salat Cipolla (Klein)": 5.0,
    "Salat Cipolla (Normal)": 9.5,
    "Salat Frutti di Mare (Normal)": 13.9,
    "Salat Hawaii (Normal)": 11.9,
    "Salat Italia (Normal)": 11.9,
    "Salat Milano (Normal)": 10.9,
    "Salat Mimo (Normal)": 13.9,
    "Salat Mista (Klein)": 5.0,
    "Salat Mista (Normal)": 8.5,
    "Salat Pollo (Normal)": 13.9,
    "Salat Pomodoro Cipolla (Klein)": 5.0,
    "Salat Pomodoro Cipolla (Normal)": 8.5,
    "Salat Pomodoro Mozzarella (Normal)": 10.9,
    "Salat Primavera (Normal)": 11.9,
    "Salat Roma (Normal)": 11.9,
    "Salat Siciliana (Normal)": 11.9,
    "Salat della Casa (Normal)": 11.9,
    "Salatplatte (10 Pers.)": 55.0,
    "Salatplatte (6 Pers.)": 35.0,
    "Salatplatte (8 Pers.)": 45.0,
    "Schweinefilet Canterella": 17.9,
    "Schweinefilet Diavolo": 17.9,
    "Schweinefilet Funghi": 17.9,
    "Schweinefilet Gorgonzola": 17.9,
    "Schweinefilet Toscana": 17.9,
    "Schweinefilet al Pepe": 17.9,
    "Spaghetti Aglio Olio e Peperoncino": 11.5,
    "Spaghetti Bolognese": 9.0,
    "Spaghetti Caprese": 12.5,
    "Spaghetti Carbonara": 13.5,
    "Spaghetti Italia": 13.5,
    "Spaghetti Pesto": 11.5,
    "Spaghetti Salmone": 12.5,
    "Spaghetti Scampi": 14.5,
    "Spaghetti Tonno": 12.5,
    "Spaghetti Vulcano scharf": 11.5,
    "Spaghetti ai Frutti di Mare": 12.5,
    "Spaghetti al Forno": 11.9,
    "Spaghetti alla Italia": 11.5,
    "Spaghetti alla Napoletana": 8.9,
    "Spaghetti alla Panna": 9.5,
    "Spaghetti alla Vegetaria": 11.5,
    "Spaghetti della Casa": 11.5,
    "Spaghetti della Chef scharf": 14.5,
    "Spinat-Tasche": 7.5,
    "Sprite (1,0l)": 3.9,
    "Steak-Pizza (Groß)": 14.9,
    "Steak-Pizza (Normal)": 13.9,
    "Steinpilz-Pizza (Groß)": 14.9,
    "Steinpilz-Pizza (Normal)": 13.9,
    "Sucuk-Pizza 1 (Groß)": 14.9,
    "Sucuk-Pizza 1 (Normal)": 13.9,
    "Sucuk-Pizza 2 (Groß)": 14.9,
    "Sucuk-Pizza 2 (Normal)": 13.9,
    "Tagliatelle Bolognese": 10.5,
    "Tagliatelle Corteccio": 12.5,
    "Tagliatelle Funghi": 10.5,
    "Tagliatelle Gamberetti": 12.9,
    "Tagliatelle Italia": 12.5,
    "Tagliatelle Napoli": 10.5,
    "Tagliatelle Romana": 11.5,
    "Tagliatelle Rustica": 13.5,
    "Tagliatelle Salmone": 13.5,
    "Tiramisu": 6.5,
    "Tonno-Tasche": 7.5,
    "Tortellini Bolognese": 10.5,
    "Tortellini Boscaiola": 11.5,
    "Tortellini Carbonara": 11.5,
    "Tortellini Italia": 13.5,
    "Tortellini Maximo": 13.5,
    "Tortellini al Forno": 13.5,
    "Tortellini alla Panna": 13.5,
    "Tortellini alla Pinocchio": 11.5,
    "Tortellini con Salmone": 13.5,
    "Tortellini nach Art des Hauses": 12.5,
    "Tris di Pasta": 13.5,
    "Vegetarische Pizza (Groß)": 14.9,
    "Vegetarische Pizza (Normal)": 13.9,
    "Vino Bianco (0,75l)": 9.9,
    "Vino Rose (0,75l)": 9.9,
    "Vino Rosso (0,75l)": 9.9,
    "Überbackener Camembert": 6.9,
    "Überbackener Schafskäse": 6.9,
    # === EXTRAS NACH GRÖẞENTIER ===
    # Tierische Extras: Dönerfleisch, Garnelen, Gorgonzola, Hähnchenbrust,
    #                   Lachs, Meeresfrüchte, Mozzarella, Muscheln, Scampi
    # --- Klein (Kleine Pizza, Taschen, gefüllte Brötchen) ---
    "Extra [Klein]: Ananas": 1.0,
    "Extra [Klein]: Artischocken": 1.0,
    "Extra [Klein]: Banane": 1.0,
    "Extra [Klein]: Blattspinat": 1.0,
    "Extra [Klein]: Broccoli": 1.0,
    "Extra [Klein]: Champignons": 1.0,
    "Extra [Klein]: Ei": 1.0,
    "Extra [Klein]: Extra Käse": 1.0,
    "Extra [Klein]: Kapern": 1.0,
    "Extra [Klein]: Knoblauch": 1.0,
    "Extra [Klein]: Mais": 1.0,
    "Extra [Klein]: Oliven": 1.0,
    "Extra [Klein]: Paprika": 1.0,
    "Extra [Klein]: Peperoni": 1.0,
    "Extra [Klein]: Salami": 1.0,
    "Extra [Klein]: Sardellen": 1.0,
    "Extra [Klein]: Schafskäse": 1.0,
    "Extra [Klein]: Schinken": 1.0,
    "Extra [Klein]: Spargel": 1.0,
    "Extra [Klein]: Spinat": 1.0,
    "Extra [Klein]: Thunfisch": 1.0,
    "Extra [Klein]: Tomaten (frisch)": 1.0,
    "Extra [Klein]: Zwiebeln": 1.0,
    "Extra [Klein]: mit extra dünnem Teig": 1.0,
    "Extra [Klein]: Dönerfleisch": 2.0,
    "Extra [Klein]: Garnelen": 2.0,
    "Extra [Klein]: Gorgonzola": 2.0,
    "Extra [Klein]: Hähnchenbrust": 2.0,
    "Extra [Klein]: Krabben": 1.0,
    "Extra [Klein]: Lachs": 2.0,
    "Extra [Klein]: Meeresfrüchte": 2.0,
    "Extra [Klein]: Mozzarella": 2.0,
    "Extra [Klein]: Muscheln": 2.0,
    "Extra [Klein]: Scampi": 2.0,
    # --- Normal (Normale/Große Pizza, Rollo, Pasta, Al Forno) ---
    "Extra: Ananas": 1.5,
    "Extra: Artischocken": 1.5,
    "Extra: Banane": 1.5,
    "Extra: Blattspinat": 1.5,
    "Extra: Broccoli": 1.5,
    "Extra: Champignons": 1.5,
    "Extra: Ei": 1.5,
    "Extra: Extra Käse": 1.5,
    "Extra: Kapern": 1.5,
    "Extra: Knoblauch": 1.5,
    "Extra: Mais": 1.5,
    "Extra: Oliven": 1.5,
    "Extra: Paprika": 1.5,
    "Extra: Peperoni": 1.5,
    "Extra: Salami": 1.5,
    "Extra: Sardellen": 1.5,
    "Extra: Schafskäse": 1.5,
    "Extra: Schinken": 1.5,
    "Extra: Spargel": 1.5,
    "Extra: Spinat": 1.5,
    "Extra: Thunfisch": 1.5,
    "Extra: Tomaten (frisch)": 1.5,
    "Extra: Zwiebeln": 1.5,
    "Extra: mit extra dünnem Teig": 1.5,
    "Extra: Dönerfleisch": 2.5,
    "Extra: Garnelen": 2.5,
    "Extra: Gorgonzola": 2.5,
    "Extra: Hähnchenbrust": 2.5,
    "Extra: Krabben": 1.5,
    "Extra: Lachs": 2.5,
    "Extra: Meeresfrüchte": 2.5,
    "Extra: Mozzarella": 2.5,
    "Extra: Muscheln": 2.5,
    "Extra: Scampi": 2.5,
    # --- Maxi ---
    "Extra [Maxi]: Ananas": 2.0,
    "Extra [Maxi]: Artischocken": 2.0,
    "Extra [Maxi]: Banane": 2.0,
    "Extra [Maxi]: Blattspinat": 2.0,
    "Extra [Maxi]: Broccoli": 2.0,
    "Extra [Maxi]: Champignons": 2.0,
    "Extra [Maxi]: Ei": 2.0,
    "Extra [Maxi]: Extra Käse": 2.0,
    "Extra [Maxi]: Kapern": 2.0,
    "Extra [Maxi]: Knoblauch": 2.0,
    "Extra [Maxi]: Mais": 2.0,
    "Extra [Maxi]: Oliven": 2.0,
    "Extra [Maxi]: Paprika": 2.0,
    "Extra [Maxi]: Peperoni": 2.0,
    "Extra [Maxi]: Salami": 2.0,
    "Extra [Maxi]: Sardellen": 2.0,
    "Extra [Maxi]: Schafskäse": 2.0,
    "Extra [Maxi]: Schinken": 2.0,
    "Extra [Maxi]: Spargel": 2.0,
    "Extra [Maxi]: Spinat": 2.0,
    "Extra [Maxi]: Thunfisch": 2.0,
    "Extra [Maxi]: Tomaten (frisch)": 2.0,
    "Extra [Maxi]: Zwiebeln": 2.0,
    "Extra [Maxi]: mit extra dünnem Teig": 2.0,
    "Extra [Maxi]: Dönerfleisch": 3.5,
    "Extra [Maxi]: Garnelen": 3.5,
    "Extra [Maxi]: Gorgonzola": 3.5,
    "Extra [Maxi]: Hähnchenbrust": 3.5,
    "Extra [Maxi]: Krabben": 2.0,
    "Extra [Maxi]: Lachs": 3.5,
    "Extra [Maxi]: Meeresfrüchte": 3.5,
    "Extra [Maxi]: Mozzarella": 3.5,
    "Extra [Maxi]: Muscheln": 3.5,
    "Extra [Maxi]: Scampi": 3.5,
    # --- Familie (Familienpizza) ---
    "Extra [Familie]: Ananas": 2.0,
    "Extra [Familie]: Artischocken": 2.0,
    "Extra [Familie]: Banane": 2.0,
    "Extra [Familie]: Blattspinat": 2.0,
    "Extra [Familie]: Broccoli": 2.0,
    "Extra [Familie]: Champignons": 2.0,
    "Extra [Familie]: Ei": 2.0,
    "Extra [Familie]: Extra Käse": 2.0,
    "Extra [Familie]: Kapern": 2.0,
    "Extra [Familie]: Knoblauch": 2.0,
    "Extra [Familie]: Krabben": 2.0,
    "Extra [Familie]: Mais": 2.0,
    "Extra [Familie]: Oliven": 2.0,
    "Extra [Familie]: Paprika": 2.0,
    "Extra [Familie]: Peperoni": 2.0,
    "Extra [Familie]: Salami": 2.0,
    "Extra [Familie]: Sardellen": 2.0,
    "Extra [Familie]: Schafskäse": 2.0,
    "Extra [Familie]: Schinken": 2.0,
    "Extra [Familie]: Spargel": 2.0,
    "Extra [Familie]: Spinat": 2.0,
    "Extra [Familie]: Thunfisch": 2.0,
    "Extra [Familie]: Tomaten (frisch)": 2.0,
    "Extra [Familie]: Zwiebeln": 2.0,
    "Extra [Familie]: mit extra dünnem Teig": 2.0,
    "Extra [Familie]: Dönerfleisch": 3.5,
    "Extra [Familie]: Garnelen": 3.5,
    "Extra [Familie]: Gorgonzola": 3.5,
    "Extra [Familie]: Hähnchenbrust": 3.5,
    "Extra [Familie]: Lachs": 3.5,
    "Extra [Familie]: Meeresfrüchte": 3.5,
    "Extra [Familie]: Mozzarella": 3.5,
    "Extra [Familie]: Muscheln": 3.5,
    "Extra [Familie]: Scampi": 3.5,
    # --- Party (Partypizza) ---
    "Extra [Party]: Ananas": 3.0,
    "Extra [Party]: Artischocken": 3.0,
    "Extra [Party]: Banane": 3.0,
    "Extra [Party]: Blattspinat": 3.0,
    "Extra [Party]: Broccoli": 3.0,
    "Extra [Party]: Champignons": 3.0,
    "Extra [Party]: Ei": 3.0,
    "Extra [Party]: Extra Käse": 3.0,
    "Extra [Party]: Kapern": 3.0,
    "Extra [Party]: Knoblauch": 3.0,
    "Extra [Party]: Krabben": 3.0,
    "Extra [Party]: Mais": 3.0,
    "Extra [Party]: Oliven": 3.0,
    "Extra [Party]: Paprika": 3.0,
    "Extra [Party]: Peperoni": 3.0,
    "Extra [Party]: Salami": 3.0,
    "Extra [Party]: Sardellen": 3.0,
    "Extra [Party]: Schafskäse": 3.0,
    "Extra [Party]: Schinken": 3.0,
    "Extra [Party]: Spargel": 3.0,
    "Extra [Party]: Spinat": 3.0,
    "Extra [Party]: Thunfisch": 3.0,
    "Extra [Party]: Tomaten (frisch)": 3.0,
    "Extra [Party]: Zwiebeln": 3.0,
    "Extra [Party]: mit extra dünnem Teig": 3.0,
    "Extra [Party]: Dönerfleisch": 4.5,
    "Extra [Party]: Garnelen": 4.5,
    "Extra [Party]: Gorgonzola": 4.5,
    "Extra [Party]: Hähnchenbrust": 4.5,
    "Extra [Party]: Lachs": 4.5,
    "Extra [Party]: Meeresfrüchte": 4.5,
    "Extra [Party]: Mozzarella": 4.5,
    "Extra [Party]: Muscheln": 4.5,
    "Extra [Party]: Scampi": 4.5,
        # Pizzabrötchen als Extra (fixer Preis)
    "Extra: Pizzabrötchen mit Soße": 3.5,
    "Extra: Pizzabrötchen mit Butter": 3.5,
    # Grill/Pfanne Extras
    "Extra: Pommes + Gemischter Salat": 0.0,
    "Extra: Palatine Fritti": 3.5,
    "Extra: Ketchup": 0.5,
    "Extra: Mayonnaise": 0.5,
    # Salat-Extras
    "Extra: Extra Dressing Joghurt": 0.5,
    "Extra: Extra Dressing Cocktail": 0.5,
    "Extra: Extra Dressing Balsamico-Essig": 0.5,
}

# ===== NEUKUNDENRABATT (Schritt 7) - LEGACY, seit 06.10. durch das Online-Rabatt-/
# Treuebonus-System (weiter unten) ERSETZT. Diese Konstanten/Funktion
# rabatt_endgueltig_verbrauchen() werden von keinem neuen Code-Pfad mehr
# aufgerufen und bleiben nur stehen, weil sie historische Daten (kunden.
# neukundenrabatt_verwendet=1, die 'neukunde'-Zeile in rabatt_reservierungen für
# den echten Bestandskunden) beschreiben, die nicht gelöscht/umgedeutet werden
# sollen. ist_rabattfaehiges_gericht() direkt darunter wird dagegen WEITERHIN
# aktiv verwendet - jetzt für die Treuebonus-Qualifikation. =====
# Fachliche Definition (bereits mit dem Kunden abgestimmt): rabatt-/qualifikations-
# fähig ist alles außer Getränken und "Weitere Beilagen"/Extras bzw. echten Extra-
# Positionen. Desserts (Tiramisu) zählen bewusst als Gericht.
NEUKUNDENRABATT_MINDESTWERT = 25.0  # Mindest-Warenwert der rabattfähigen Gerichte
NEUKUNDENRABATT_PROZENT = 0.10      # 10 %

# Diese beiden Listen sind exakt die Artikelnamen aus den gleichnamigen Speisekarten-
# Abschnitten "Getränke" und "Weitere Beilagen" (index.html) - geprüft gegen PREISE:
# zusammen mit der "Extra"-Präfix-Regel unten decken sie lückenlos alle 517
# PREISE-Einträge ab (323 qualifizierende Gerichte, 179 Extra-Positionen, 10
# Getränke, 5 Weitere Beilagen). Werden neue Getränke/Beilagen in die Speisekarte
# aufgenommen, müssen sie hier ergänzt werden.
NEUKUNDENRABATT_GETRAENKE_NAMEN = {
    "Coca Cola (1,0l)", "Coca Cola light (1,0l)", "Fanta Orange (1,0l)", "Sprite (1,0l)",
    "Mineralwasser (0,75l)", "Vino Bianco (0,75l)", "Vino Rosso (0,75l)", "Vino Rose (0,75l)",
    "Chianti (0,75l)", "Lambrusco (0,75l)",
}
NEUKUNDENRABATT_BEILAGEN_NAMEN = {"Butter", "Soße", "Oliven", "Peperoni", "Schafskäse"}


def ist_rabattfaehiges_gericht(name: str) -> bool:
    """Bestimmt AUSSCHLIESSLICH serverseitig anhand der bestehenden Speisekarten-/
    Preisstruktur (PREISE-Namenskonvention + die beiden Listen oben), ob ein Artikel
    als "echtes Gericht" zählt - niemals anhand eines vom Client mitgeschickten,
    frei manipulierbaren Flags. Ursprünglich für den (jetzt ersetzten)
    Neukundenrabatt eingeführt; seit dem Online-Rabatt-/Treuebonus-System ist dies
    zugleich exakt die Qualifikationsregel für den Treuezähler ("mindestens ein
    echtes Gericht" - Getränke/"Weitere Beilagen"/Extras qualifizieren nicht, Pizza
    + Getränk zählt als eine qualifizierende Bestellung, Desserts zählen als
    Gericht). "Lieferkosten" ist kein PREISE-Artikel (wird erst in
    berechne_bestellung als eigener Posten ergänzt) und daher hier zur Klarheit
    ebenfalls explizit ausgeschlossen. Echte Extra-Positionen sind in PREISE
    ausnahmslos mit dem Präfix "Extra" benannt (z. B. "Extra: Ananas",
    "Extra [Klein]: Salami", "Extra: Extra Dressing Joghurt", "Extra: Mayonnaise")."""
    if name == "Lieferkosten":
        return False
    if name.startswith("Extra"):
        return False
    if name in NEUKUNDENRABATT_GETRAENKE_NAMEN:
        return False
    if name in NEUKUNDENRABATT_BEILAGEN_NAMEN:
        return False
    return True


def rabattfaehigen_warenwert_berechnen(artikel_liste) -> float:
    """LEGACY (siehe Hinweis oben) - wurde für die 25-€-Mindestwertprüfung des
    bisherigen Neukundenrabatts gebraucht. Das neue System rabattiert den
    GESAMTEN Warenwert (artikel_summe in berechne_bestellung), nicht nur die
    Gerichte, und kennt keinen Mindestwert mehr - diese Funktion wird daher von
    keinem neuen Code-Pfad mehr aufgerufen. Summiert ausschließlich die
    rabattfähigen (qualifizierenden) Artikel einer Bestellung, sauber auf Cent
    gerundet."""
    summe = sum(
        PREISE[a.name] for a in artikel_liste
        if a.name in PREISE and ist_rabattfaehiges_gericht(a.name)
    )
    return round(summe, 2)


def rabatt_endgueltig_verbrauchen(order_id: str, kunde_id: int) -> None:
    """Markiert den Neukundenrabatt für diesen Kunden endgültig als verbraucht. Wird
    genau in dem Moment aufgerufen, in dem eine Bestellung mit rabatt_typ='neukunde'
    tatsächlich final/bezahlt wird: bei Barzahlung sofort beim Anlegen (status
    'eingegangen' ist dort bereits der Endzustand), bei Stripe erst im Webhook bei
    bestätigter Zahlung (siehe dortiger Kommentar) - nicht schon bei einer
    abgebrochenen oder fehlgeschlagenen Stripe-Zahlung, die dauerhaft bei
    'warte_auf_zahlung' verharrt.

    Das bedingte UPDATE (WHERE neukundenrabatt_verwendet = 0) ist eine einfache,
    atomare Absicherung gegen den seltenen Fall, dass für denselben Kunden zwei
    Bestellungen mit Neukundenrabatt parallel abgeschlossen werden (z. B. zwei
    gleichzeitig offene Checkout-Versuche). Im Sinne von "noch keine große
    Anti-Fraud-Architektur" wird dieser Sonderfall nur über die bereits vorhandene
    risiko_meldungen-Tabelle protokolliert (für eine manuelle Kontrolle im
    Dashboard), nicht blockiert oder rückabgewickelt - ein bereits erfolgter
    Zahlungsvorgang (bar kassiert oder bei Stripe bezahlt) kann ohnehin nicht
    rückwirkend zu einem anderen Preis gemacht werden."""
    conn = get_db()
    cur = conn.execute(
        "UPDATE kunden SET neukundenrabatt_verwendet = 1 WHERE id = ? AND neukundenrabatt_verwendet = 0",
        (kunde_id,),
    )
    bereits_anderweitig_verbraucht = cur.rowcount == 0
    conn.execute(
        "UPDATE rabatt_reservierungen SET status = 'verbraucht' WHERE order_id = ?",
        (order_id,),
    )
    if bereits_anderweitig_verbraucht:
        conn.execute(
            "INSERT INTO risiko_meldungen (kunde_id, grund, erstellt_um) VALUES (?, ?, ?)",
            (kunde_id, f"Neukundenrabatt evtl. doppelt gewährt (Bestellung {order_id})", jetzt_iso()),
        )
    conn.commit()
    conn.close()


# ===== ONLINE-RABATT + TREUEBONUS (ersetzt seit 06.10. den Neukundenrabatt) =====
# Entscheidungen (mit dem Kunden final abgestimmt, siehe Freigabe vom 06.10.):
# - Jede Bestellung über die Website erhält 10% Online-Rabatt auf den gesamten
#   Warenwert inkl. Getränke/Extras, aber ohne Lieferkosten. Kein Mindestwert.
# - Jede 5. qualifizierende Bestellung erhält zusätzlich 10% Treuebonus, ebenfalls
#   auf dem ursprünglichen (nicht dem schon reduzierten) Warenwert - zusammen also
#   echte 20% auf diese Bestellung.
# - Qualifizierend für den Treuezähler ist eine Bestellung nur, wenn sie
#   mindestens ein echtes Gericht enthält (ist_rabattfaehiges_gericht()). Reine
#   Getränke-/Extra-Bestellungen bekommen den Online-Rabatt, zählen aber nicht.
# - Der Zähler (kunden.treue_zaehler) wird AUSSCHLIESSLICH beim tatsächlichen
#   Erst-Erreichen von 'fertig' erhöht (treue_ereignis_eintragen(), aufgerufen aus
#   /dashboard/api/bestellungen/{order_id}/fertig) - niemals bei Bestellung oder
#   Zahlungseingang. Das gilt identisch für Bar- und Stripe-Bestellungen, weil
#   beide am Ende durch denselben Dashboard-Workflow laufen.
# - Steht ein Kunde bei 4/5 (treue_zaehler % 5 == 4), darf der Bonus gleichzeitig
#   nur für EINE offene Bestellung reserviert sein (treue_bonus_reservieren(),
#   abgesichert durch den partiellen UNIQUE-Index in init_db()). Weitere parallel
#   offene Bestellungen desselben Kunden bekommen in dieser Zeit nur den
#   Online-Rabatt - zählen aber bei eigenem Erreichen von 'fertig' trotzdem ganz
#   normal für den Zähler.
# - Wird die reservierte Bestellung storniert/nicht bezahlt/erreicht sie nie
#   'fertig', darf der Bonus nicht verloren gehen: treue_reservierung_stale_freigeben()
#   gibt eine Reservierung automatisch wieder frei, deren Bestellung erkennbar
#   nie fertig werden wird. Es gibt in diesem System KEINEN Storno-Endpunkt; die
#   einzige real vorkommende Form von "nicht bezahlt" ist ein abgebrochener
#   Stripe-Checkout, der dauerhaft bei 'warte_auf_zahlung' verharrt - das ist
#   die praktische, im Code prüfbare Definition von "wird nie fertig".
ONLINE_RABATT_PROZENT = 0.10   # 10% auf jede Bestellung
TREUE_BONUS_PROZENT = 0.10     # zusätzliche 10% bei jeder 5. qualifizierenden Bestellung
TREUE_ZYKLUS = 5
# Wie lange eine Stripe-Bestellung unbezahlt bei 'warte_auf_zahlung' stehen darf,
# bevor ihre Treue-Reservierung als abgebrochen gilt und automatisch freigegeben
# wird. Vom Kunden festgelegt: 30 Minuten.
TREUE_RESERVIERUNG_TIMEOUT_MINUTEN = 30


def treue_reservierung_stale_freigeben(kunde_id: int) -> None:
    """Gibt eine veraltete Treue-Reservierung dieses Kunden automatisch wieder
    frei (status 'reserviert' -> 'freigegeben'), wenn die zugehörige Bestellung
    erkennbar nie 'fertig' werden wird: seit mehr als
    TREUE_RESERVIERUNG_TIMEOUT_MINUTEN unbezahlt bei 'warte_auf_zahlung' (ein
    abgebrochener Stripe-Checkout). Ohne diese Freigabe würde der Bonus-Slot für
    den Kunden dauerhaft blockiert bleiben, obwohl diese Bestellung nie zählen
    wird. Wird vor jedem Reservierungsversuch aufgerufen (siehe
    treue_bonus_reservieren())."""
    conn = get_db()
    grenze = (datetime.now(timezone.utc) - timedelta(minutes=TREUE_RESERVIERUNG_TIMEOUT_MINUTEN)).isoformat()
    conn.execute(
        """UPDATE rabatt_reservierungen
           SET status = 'freigegeben'
           WHERE kunde_id = ? AND rabatt_typ = 'treue' AND status = 'reserviert'
             AND order_id IN (
                 SELECT id FROM bestellungen WHERE status = 'warte_auf_zahlung' AND erstellt_um < ?
             )""",
        (kunde_id, grenze),
    )
    conn.commit()
    conn.close()


def treue_bonus_reservieren(order_id: str, kunde_id: int, aktueller_zaehler: int) -> bool:
    """Versucht, für die kommende (qualifizierende) Bestellung den Treuebonus-Slot
    atomar zu reservieren. Gibt True zurück, wenn diese Bestellung jetzt mit dem
    zusätzlichen 10%-Bonus berechnet werden soll, sonst False.

    aktueller_zaehler ist der zuletzt BESTÄTIGTE Zählerstand (kunden.treue_zaehler,
    nur bei echtem Erreichen von 'fertig' erhöht). Das ist eine Prognose: Diese
    Bestellung WÜRDE die TREUE_ZYKLUS-te sein, wenn sie als Nächste des Kunden
    fertig wird. Der partielle UNIQUE-Index auf rabatt_reservierungen
    (kunde_id, WHERE rabatt_typ='treue' AND status='reserviert') sorgt dafür,
    dass bei mehreren gleichzeitig offenen Bestellungen desselben Kunden
    garantiert nur die ERSTE, die hier erfolgreich reserviert, den Bonus
    bekommt - alle anderen erhalten False und damit nur den Online-Rabatt."""
    if aktueller_zaehler % TREUE_ZYKLUS != TREUE_ZYKLUS - 1:
        return False

    treue_reservierung_stale_freigeben(kunde_id)

    conn = get_db()
    try:
        conn.execute(
            """INSERT INTO rabatt_reservierungen (order_id, kunde_id, rabatt_typ, status, erstellt_um)
               VALUES (?, ?, 'treue', 'reserviert', ?)""",
            (order_id, kunde_id, jetzt_iso()),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        conn.rollback()
        return False
    finally:
        conn.close()


def treue_bonus_aktuell_frei(kunde: sqlite3.Row) -> bool:
    """Rein informativ fürs Frontend (Live-Vorschau im Warenkorb, analog zum
    bisherigen 'neukundenrabatt_verfuegbar'): true, wenn eine jetzt eingehende
    qualifizierende Bestellung dieses Kunden den Treuebonus bekommen WÜRDE - d.h.
    der Kunde steht bei 4/5 (o.ä.) UND der Bonus-Slot ist gerade nicht durch eine
    andere offene Bestellung reserviert. Liest/schreibt dabei nichts Endgültiges
    (keine Reservierung!) - die eigentliche, verbindliche Prüfung/Reservierung
    passiert ausschließlich in treue_bonus_reservieren() beim tatsächlichen
    Absenden einer Bestellung."""
    if kunde["treue_zaehler"] % TREUE_ZYKLUS != TREUE_ZYKLUS - 1:
        return False
    treue_reservierung_stale_freigeben(kunde["id"])
    conn = get_db()
    aktive_reservierung = conn.execute(
        "SELECT 1 FROM rabatt_reservierungen WHERE kunde_id = ? AND rabatt_typ = 'treue' AND status = 'reserviert'",
        (kunde["id"],),
    ).fetchone()
    conn.close()
    return aktive_reservierung is None


def treue_ereignis_eintragen(order_id: str, kunde_id: int) -> None:
    """Zählt eine Bestellung endgültig für den Treuezähler. Wird ausschließlich
    aus /dashboard/api/bestellungen/{order_id}/fertig aufgerufen, und auch dort
    nur, wenn der rowcount-Guard dort einen echten ERST-Übergang auf 'fertig'
    bestätigt hat (status war vorher != 'fertig'). Die UNIQUE-Constraint auf
    treue_ereignisse.order_id ist eine zweite, unabhängige Absicherung gegen
    Doppelzählung (z. B. durch einen parallelen Request) - ein Insertversuch für
    eine order_id, die schon einmal gezählt wurde, schlägt mit IntegrityError
    fehl und wird hier als "bereits gezählt, nichts tun" behandelt.

    Prüft die Gerichte-Qualifikation hier noch einmal unabhängig anhand der
    tatsächlich gespeicherten artikel_json (nicht anhand eines evtl. zur
    Bestellzeit gesetzten Flags) - und markiert, falls vorhanden, eine
    'treue'-Reservierung dieser order_id als 'verbraucht'. Bestellungen ohne
    Kundenkonto (kunde_id IS NULL, alte Gastbestellungen vor Schritt 5) werden
    gar nicht erst mit kunde_id aufgerufen (siehe Aufrufer)."""
    conn = get_db()
    zeile = conn.execute(
        "SELECT artikel_json FROM bestellungen WHERE id = ?", (order_id,)
    ).fetchone()
    if zeile is None:
        conn.close()
        return

    artikel = json.loads(zeile["artikel_json"])
    qualifiziert = any(
        a["name"] in PREISE and ist_rabattfaehiges_gericht(a["name"]) for a in artikel
    )
    if not qualifiziert:
        conn.close()
        return

    zaehler_zeile = conn.execute("SELECT treue_zaehler FROM kunden WHERE id = ?", (kunde_id,)).fetchone()
    if zaehler_zeile is None:
        conn.close()
        return
    neuer_zaehler = zaehler_zeile["treue_zaehler"] + 1

    try:
        conn.execute(
            """INSERT INTO treue_ereignisse (kunde_id, order_id, erstellt_um, zaehlerstand_danach)
               VALUES (?, ?, ?, ?)""",
            (kunde_id, order_id, jetzt_iso(), neuer_zaehler),
        )
    except sqlite3.IntegrityError:
        # order_id wurde bereits gezählt (z. B. durch einen parallelen Request) -
        # das ist exakt der Schutz, den diese UNIQUE-Constraint bieten soll.
        conn.rollback()
        conn.close()
        return

    conn.execute("UPDATE kunden SET treue_zaehler = ? WHERE id = ?", (neuer_zaehler, kunde_id))
    conn.execute(
        """UPDATE rabatt_reservierungen SET status = 'verbraucht'
           WHERE order_id = ? AND rabatt_typ = 'treue' AND status = 'reserviert'""",
        (order_id,),
    )
    conn.commit()
    conn.close()


# Seit Schritt 5 ist eine gültige Kundensession für /bestellen verpflichtend
# (pruefe_kunden_login() als Dependency). Ohne gültige Session lehnt FastAPI den
# Request bereits VOR dem Funktionskörper mit 401 ab - es entsteht in diesem Fall
# keine Zeile in bestellungen. Gastbestellungen sind damit nicht mehr möglich; alte
# Bestellungen mit kunde_id=NULL aus der Zeit davor bleiben unverändert erhalten.
@app.post("/bestellen")
def bestellen(bestellung: Bestellung, kunde: sqlite3.Row = Depends(pruefe_kunden_login)):
    if not staging_zugang_erlaubt(kunde["email"]):
        raise HTTPException(status_code=403, detail="Bestellungen sind aktuell auf ausgewählte Tester beschränkt.")

    # Name und E-Mail kommen AUSSCHLIESSLICH aus dem serverseitig geprüften Kundenkonto,
    # nicht aus dem Request-Body - ein Client kann sich damit nicht als jemand anderes
    # ausgeben. Telefon und Lieferadresse bleiben vorerst Teil des normalen Formulars.
    bestellung.name = f"{kunde['vorname']} {kunde['nachname']}".strip()
    bestellung.email = kunde["email"]

    # Security-Fix #4 (Security-Audit Schritt 2/12): telefon/adresse/hinweis zuerst
    # auf Laenge/Format pruefen (identisch zu /checkout-session) - noch bevor
    # ueberhaupt eine order_id erzeugt wird. Klarer 4xx-Fehler bei ungueltigen
    # Eingaben; der JSON-Body behaelt zusaetzlich status/message bei, damit das
    # bestehende Frontend (liest data.message, nicht den HTTP-Status) unveraendert
    # funktioniert.
    fehler = bestelldaten_validieren(bestellung)
    if fehler:
        return JSONResponse(status_code=422, content={"status": "error", "message": fehler})

    # order_id wird hier (statt erst in bestellung_speichern()) erzeugt, weil eine
    # evtl. Treuebonus-Reservierung in berechne_bestellung() bereits atomar an
    # diese order_id gebunden wird (siehe treue_bonus_reservieren()). tracking_token
    # (Security-Fix #3) wird unabhaengig davon direkt mit erzeugt - er dient nur der
    # OEFFENTLICHEN Statusabfrage und hat mit der Rabatt-/Treue-Logik nichts zu tun.
    order_id = neue_bestellungs_id()
    tracking_token = neue_tracking_token()
    finale_artikel, endsumme, fehler, rabatt_info = berechne_bestellung(bestellung, kunde, order_id=order_id)
    if fehler:
        print("❌ Bestellung abgelehnt:", fehler)
        return {"status": "error", "message": fehler}

    #  NUR HIER ist es wirklich eine gültige Bestellung
    bestellung.artikel = finale_artikel
    bestellung.gesamt = endsumme
    # kunde_id stammt ausschließlich aus der geprüften Session (kunde["id"]) - niemals
    # aus einem vom Client mitgeschickten Feld, ein solches existiert im Bestellung-
    # Modell auch gar nicht. rabatt_info kommt ausschließlich aus berechne_bestellung(),
    # niemals vom Client.
    bestellung_speichern(bestellung, status="eingegangen", kunde_id=kunde["id"], order_id=order_id,
                          tracking_token=tracking_token, rabatt_info=rabatt_info)

    print("✅ Neue Bestellung akzeptiert:", order_id)
    print("Name:", bestellung.name)
    print("Telefon:", bestellung.telefon)
    print("E-Mail:", bestellung.email)
    print("Adresse:", bestellung.adresse)
    print("Hinweis:", bestellung.hinweis)
    print("Artikel:")

    for artikel in bestellung.artikel:
        print("-", artikel.name, "-", artikel.preis, "€")

    print("Gesamt:", endsumme, "€")

    sende_bestellbestaetigung(bestellung.email, bestellung.name, order_id, bestellung.bestellart, bestellung.artikel, endsumme, tracking_token)

    return {"status": "ok", "order_id": order_id, "tracking_url": f"verfolgen.html?token={tracking_token}"}


# ===== STRIPE: CHECKOUT SESSION ERSTELLEN =====
# Seit Schritt 5 ebenfalls verpflichtend über pruefe_kunden_login() abgesichert - siehe
# Kommentar bei /bestellen. Der bestehende Stripe-Ablauf und der Webhook bleiben
# ansonsten unverändert; kunde_id wird bereits beim Anlegen der Bestellzeile
# (Status "warte_auf_zahlung") gespeichert, nicht erst im Webhook.
@app.post("/checkout-session")
def checkout_session(bestellung: Bestellung, kunde: sqlite3.Row = Depends(pruefe_kunden_login)):
    if not staging_zugang_erlaubt(kunde["email"]):
        raise HTTPException(status_code=403, detail="Bestellungen sind aktuell auf ausgewählte Tester beschränkt.")

    # Name und E-Mail kommen AUSSCHLIESSLICH aus dem serverseitig geprüften Kundenkonto,
    # analog zu /bestellen.
    bestellung.name = f"{kunde['vorname']} {kunde['nachname']}".strip()
    bestellung.email = kunde["email"]

    # Security-Fix #4 (Security-Audit Schritt 2/12): identische Pruefung wie bei
    # /bestellen - siehe dortiger Kommentar.
    fehler = bestelldaten_validieren(bestellung)
    if fehler:
        return JSONResponse(status_code=422, content={"status": "error", "message": fehler})

    # order_id wird hier (statt erst in bestellung_speichern()) erzeugt - siehe
    # Kommentar bei /bestellen. Preise, Öffnungszeiten, Adresse/Liefergebiet zuerst
    # validieren (genau wie bei /bestellen); kunde wird mitgegeben, damit
    # berechne_bestellung() Online-Rabatt und Treuebonus serverseitig prüfen und
    # berechnen kann - niemals anhand von Client-Angaben.
    order_id = neue_bestellungs_id()
    tracking_token = neue_tracking_token()
    finale_artikel, endsumme, fehler, rabatt_info = berechne_bestellung(bestellung, kunde, order_id=order_id)
    if fehler:
        return {"status": "error", "message": fehler}

    bestellung.artikel = finale_artikel
    bestellung.gesamt = endsumme
    # berechnete_summe steckt bereits den ggf. abgezogenen Online-Rabatt/Treuebonus -
    # Stripe bekommt dadurch automatisch exakt den rabattierten Endbetrag als unit_amount.
    berechnete_summe = endsumme

    # Artikelliste als lesbaren Text für Stripe-Beschreibung
    artikel_text = ", ".join(
        f"{a.name}" for a in bestellung.artikel
    )

    # Zahlungsmethoden je nach Auswahl
    if bestellung.zahlung == "paypal":
        payment_methods = ["paypal"]
    elif bestellung.zahlung == "kreditkarte":
        payment_methods = ["card"]
    else:
        payment_methods = ["card", "paypal"]

    # Bestellung schon jetzt speichern (Status: wartet auf Zahlung), damit order_id
    # (oben bereits erzeugt) in Stripe und die Erfolgsseite eingebettet werden kann.
    # kunde_id wird hier bereits verbindlich gesetzt, nicht erst im Webhook. Eine evtl.
    # Treuebonus-Reservierung wurde oben in berechne_bestellung() bereits angelegt -
    # bleibt sie unbezahlt (abgebrochener Checkout), gibt
    # treue_reservierung_stale_freigeben() sie nach Ablauf des Timeouts automatisch
    # wieder frei, siehe dortiger Kommentar.
    bestellung_speichern(bestellung, status="warte_auf_zahlung", kunde_id=kunde["id"], order_id=order_id,
                          tracking_token=tracking_token, rabatt_info=rabatt_info)

    try:
        session = stripe.checkout.Session.create(
            allowed_payment_method_types=payment_methods,
            line_items=[{
                "price_data": {
                    "currency": "eur",
                    "product_data": {
                        "name": "Bestellung Pizzeria Pinocchio",
                        "description": artikel_text[:500],  # max 500 Zeichen
                    },
                    "unit_amount": int(round(berechnete_summe * 100)),  # in Cent
                },
                "quantity": 1,
            }],
            mode="payment",
            # order_id bleibt zur Anzeige/Referenz in der URL (z.B. falls der Kunde
            # telefonisch Kontakt aufnimmt); fuer den eigentlichen Status-Abruf/Tracking-
            # Link auf success.html zaehlt seit Security-Fix #3 ausschliesslich token.
            success_url=f"{SITE_URL}/success.html?order_id={order_id}&token={tracking_token}&session_id={{CHECKOUT_SESSION_ID}}",
            cancel_url=f"{SITE_URL}/#bestellen",
            metadata={
                "order_id": order_id,
                "kunde_name": bestellung.name,
                "telefon": bestellung.telefon,
                "adresse": bestellung.adresse,
                "hinweis": bestellung.hinweis or "",
                "artikel": artikel_text[:500],
                "gesamt": str(berechnete_summe),
            }
        )
        print("━" * 40)
        print(f"💳 NEUE ONLINE-BESTELLUNG ({bestellung.zahlung.upper()})")
        print(f"Name:     {bestellung.name}")
        print(f"Telefon:  {bestellung.telefon}")
        print(f"E-Mail:   {bestellung.email}")
        print(f"Adresse:  {bestellung.adresse}")
        if bestellung.hinweis:
            print(f"Hinweis:  {bestellung.hinweis}")
        print("Artikel:")
        for artikel in bestellung.artikel:
            print(f"  - {artikel.name}  {artikel.preis:.2f} €")
        print(f"Gesamt:   {berechnete_summe:.2f} €")
        print("━" * 40)
        return {"url": session.url}

    except stripe.error.AuthenticationError:
        return {"status": "error", "message": "Stripe API-Key fehlt oder ungültig."}
    except Exception as e:
        print("Stripe Fehler:", e)
        return {"status": "error", "message": "Fehler beim Erstellen der Zahlung."}


# ===== STRIPE: WEBHOOK (Zahlung bestätigt) =====
@app.post("/webhook")
async def stripe_webhook(request: Request):
    payload = await request.body()
    sig_header = request.headers.get("stripe-signature")

    try:
        event = stripe.Webhook.construct_event(
            payload, sig_header, STRIPE_WEBHOOK_SECRET
        )
    except stripe.error.SignatureVerificationError:
        return {"status": "error", "message": "Ungültige Webhook-Signatur"}

    if event["type"] == "checkout.session.completed":
        session = event["data"]["object"]
        # Seit neueren stripe-python-Versionen ist das Event-Objekt (StripeObject)
        # kein echtes Dict mehr - .get(...) darauf wirft einen AttributeError
        # ("'get' is a dict method, but a StripeObject is not a dict."). getattr(...)
        # mit demselben Default-Wert verhält sich hier identisch zum ursprünglich
        # gemeinten .get(key, default), funktioniert aber auch mit StripeObject.
        meta = getattr(session, "metadata", {})
        order_id = getattr(meta, "order_id", None)

        if order_id:
            conn = get_db()
            update_ergebnis = conn.execute(
                "UPDATE bestellungen SET status = 'eingegangen' WHERE id = ? AND status = 'warte_auf_zahlung'",
                (order_id,),
            )
            # rowcount > 0 heißt: DIESER Webhook-Aufruf hat den Übergang gerade eben
            # tatsächlich vollzogen (nicht z. B. eine erneute Zustellung desselben
            # Events durch Stripe, die die Zeile bereits vorher auf 'eingegangen'
            # vorfindet). Nur dann darf ein evtl. reservierter Neukundenrabatt jetzt
            # als endgültig verbraucht gelten - siehe rabatt_endgueltig_verbrauchen().
            neu_uebergegangen = update_ergebnis.rowcount > 0
            conn.commit()
            zeile = conn.execute("SELECT * FROM bestellungen WHERE id = ?", (order_id,)).fetchone()
            conn.close()

            if zeile is not None and neu_uebergegangen and zeile["rabatt_typ"] == "neukunde":
                rabatt_endgueltig_verbrauchen(order_id, zeile["kunde_id"])

            # Bestellbestätigung erst jetzt verschicken (Zahlung ist bestätigt,
            # nicht schon beim Erstellen der Stripe-Session) - UND nur beim echten
            # Erst-Uebergang (neu_uebergegangen), analog zur Neukundenrabatt-Absicherung
            # oben. Ohne dieses zweite neu_uebergegangen wuerde jede erneute Zustellung
            # desselben Stripe-Events (Retry) die Bestellbestaetigung ein weiteres Mal
            # verschicken, obwohl der Status bereits korrekt nur einmal gesetzt wird -
            # das war der gefundene Fehler.
            if zeile is not None and neu_uebergegangen:
                sende_bestellbestaetigung(
                    zeile["email"], zeile["name"], order_id, zeile["bestellart"],
                    json.loads(zeile["artikel_json"]), zeile["gesamt"], zeile["tracking_token"],
                )

        print("✅ Zahlung eingegangen!", order_id or "")
        print("Name:", getattr(meta, "kunde_name", None))
        print("Telefon:", getattr(meta, "telefon", None))
        print("Adresse:", getattr(meta, "adresse", None))
        print("Hinweis:", getattr(meta, "hinweis", None))
        print("Artikel:", getattr(meta, "artikel", None))
        print("Gesamt:", getattr(meta, "gesamt", None), "€")
        print("Zahlungs-ID:", getattr(session, "id", None))

    return {"status": "ok"}


def maskiere_email(email: str) -> str:
    """Maskiert eine E-Mail-Adresse für die Anzeige auf der öffentlichen
    Tracking-Seite (kein Login nötig), z. B. max@gmail.com -> m***@gmail.com.
    Die volle Adresse wird dabei nie an diesen öffentlichen Endpunkt gegeben."""
    if not email or "@" not in email:
        return ""
    lokal, _, domain = email.partition("@")
    if not lokal or not domain:
        return ""
    return f"{lokal[0]}***@{domain}"


# ===== ÖFFENTLICH: STATUS EINER BESTELLUNG (für verfolgen.html) =====
# Security-Fix #3: nicht mehr ueber die kurze order_id (nur 32 Bit Entropie,
# uuid4().hex[:8]) erreichbar, sondern ausschliesslich ueber den separaten,
# kryptografisch zufaelligen tracking_token (256 Bit, siehe neue_tracking_token()
# und die additive DB-Migration in init_db()). Die order_id selbst bleibt
# unveraendert die sichtbare interne Bestellnummer (Dashboard, Bon, Mails),
# ist aber ab sofort allein nicht mehr ausreichend, um den oeffentlichen Status
# abzurufen. Zusaetzlich rate-limited nach IP: gezaehlt wird dabei bewusst NUR
# ein nicht existierender Token (echte Brute-Force-Indikation) - ein gueltiger
# Token, dessen Bestellung noch auf die Stripe-Zahlung wartet, zaehlt NICHT als
# Fehlversuch, sonst wuerde success.html mit seinem eigenen, legitimen
# Polling (siehe dort) versehentlich sich selbst aussperren.
@app.get("/status/{token}")
def bestell_status(token: str, request: Request):
    # Reihenfolge ist hier bewusst wichtig: zuerst nachschauen, ob der Token
    # UEBERHAUPT gueltig ist, und das Rate Limit nur im Fehlerfall auswerten/
    # aufzeichnen. So wird ein gueltiger Token NIE durch eine IP-Sperre blockiert,
    # egal wie viele falsche Tokens zuvor von derselben IP kamen (z.B. ein
    # geteiltes Firmen-/Mobilfunknetz) - verfolgen.html/success.html koennen sich
    # dadurch mit ihrem eigenen, legitimen Polling niemals selbst aussperren.
    # Nur das FINDEN eines gueltigen Tokens per Durchprobieren bleibt begrenzt.
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM bestellungen WHERE tracking_token = ?", (token,)
    ).fetchone()
    conn.close()

    if row is None:
        ip = echte_client_ip(request)
        schluessel = f"status_abfrage:ip:{ip}"
        rate_limit_pruefen(schluessel, STATUS_RATE_LIMIT_IP_MAX, STATUS_RATE_LIMIT_IP_FENSTER)
        rate_limit_ereignis_aufzeichnen(schluessel)
        raise HTTPException(status_code=404, detail="Bestellung nicht gefunden")

    if row["status"] == "warte_auf_zahlung":
        raise HTTPException(status_code=404, detail="Bestellung nicht gefunden")

    return {
        "order_id": row["id"],
        "status": row["status"],
        "bestellart": row["bestellart"],
        "erstellt_um": row["erstellt_um"],
        "artikel": json.loads(row["artikel_json"]),
        "gesamt": row["gesamt"],
        "eta_minuten": row["eta_minuten"],
        "eta_gesetzt_um": row["eta_gesetzt_um"],
        "email_maskiert": maskiere_email(row["email"]),
    }


# ===== DASHBOARD: BESTELLUNGEN AUFLISTEN (passwortgeschützt) =====
@app.get("/dashboard/api/bestellungen")
def dashboard_bestellungen(user: str = Depends(pruefe_dashboard_login)):
    conn = get_db()
    rows = conn.execute(
        """SELECT * FROM bestellungen
           WHERE status IN ('eingegangen', 'bestaetigt')
           ORDER BY erstellt_um ASC"""
    ).fetchall()
    conn.close()

    return [
        {
            "order_id": r["id"],
            "erstellt_um": r["erstellt_um"],
            "name": r["name"],
            "telefon": r["telefon"],
            "adresse": r["adresse"],
            "hinweis": r["hinweis"],
            "artikel": json.loads(r["artikel_json"]),
            "gesamt": r["gesamt"],
            "zahlung": r["zahlung"],
            "status": r["status"],
            "bestellart": r["bestellart"],
            "eta_minuten": r["eta_minuten"],
            "eta_gesetzt_um": r["eta_gesetzt_um"],
            # Online-Rabatt/Treuebonus (siehe berechne_bestellung()/bestellung_speichern()) -
            # werden hier nur zur ANZEIGE ausgegeben (z. B. für den Bestellzettel im
            # Dashboard), nicht neu berechnet. r["gesamt"] bleibt unverändert die bereits
            # rabattierte Endsumme.
            "rabatt_typ": r["rabatt_typ"],
            "rabatt_betrag": r["rabatt_betrag"],
            "online_rabatt_betrag": r["online_rabatt_betrag"],
            "treue_rabatt_betrag": r["treue_rabatt_betrag"],
        }
        for r in rows
    ]


# ===== DASHBOARD: FERTIGSTELLUNGSZEIT SETZEN =====
@app.post("/dashboard/api/bestellungen/{order_id}/eta")
def dashboard_eta_setzen(order_id: str, eingabe: EtaEingabe, user: str = Depends(pruefe_dashboard_login)):
    conn = get_db()
    row = conn.execute("SELECT * FROM bestellungen WHERE id = ?", (order_id,)).fetchone()
    if row is None:
        conn.close()
        raise HTTPException(status_code=404, detail="Bestellung nicht gefunden")

    # Atomarer Guard direkt im UPDATE: ETA darf nur beim echten Erst-Uebergang
    # 'eingegangen' -> 'bestaetigt' gesetzt werden (analog zum rowcount-Guard bei
    # dashboard_fertig()). Ein zweiter Aufruf fuer dieselbe Bestellung - egal ob mit
    # identischer oder anderer eta_minuten, und egal ob die Bestellung inzwischen
    # 'bestaetigt' oder schon 'fertig' ist - findet die Zeile nicht mehr bei
    # status='eingegangen' vor: rowcount bleibt 0, nichts wird ueberschrieben, keine
    # zweite ETA-Mail wird verschickt. Eine nicht existierende order_id wurde bereits
    # oben (404) behandelt.
    update_ergebnis = conn.execute(
        "UPDATE bestellungen SET status = 'bestaetigt', eta_minuten = ?, eta_gesetzt_um = ? "
        "WHERE id = ? AND status = 'eingegangen'",
        (eingabe.eta_minuten, jetzt_iso(), order_id),
    )
    neu_gesetzt = update_ergebnis.rowcount == 1
    conn.commit()
    conn.close()

    if neu_gesetzt:
        # Zweite Bestätigungsmail: Zeit ist jetzt vom Restaurant bestätigt. Wird durch
        # den Guard oben garantiert nur noch genau einmal pro Bestellung verschickt.
        fertig_um = datetime.now(timezone.utc).astimezone(BERLIN_TZ) + timedelta(minutes=eingabe.eta_minuten)
        sende_eta_bestaetigung(row["email"], row["name"], order_id, row["bestellart"], eingabe.eta_minuten, fertig_um, row["tracking_token"])

    return {"status": "ok"}


# ===== DASHBOARD: BESTELLUNG ALS FERTIG MARKIEREN =====
@app.post("/dashboard/api/bestellungen/{order_id}/fertig")
def dashboard_fertig(order_id: str, user: str = Depends(pruefe_dashboard_login)):
    conn = get_db()
    row = conn.execute("SELECT id, kunde_id FROM bestellungen WHERE id = ?", (order_id,)).fetchone()
    if row is None:
        conn.close()
        raise HTTPException(status_code=404, detail="Bestellung nicht gefunden")

    # rowcount-Guard: Das UPDATE greift nur, wenn der Status gerade JETZT
    # tatsächlich zum ersten Mal auf 'fertig' wechselt. Ein zweiter Klick, ein
    # Dashboard-Reload oder ein erneuter Request auf dieselbe order_id findet die
    # Zeile bereits bei 'fertig' vor und ändert nichts mehr - neu_uebergegangen
    # bleibt dann False, der Treuezähler wird nicht erneut erhöht.
    update_ergebnis = conn.execute(
        "UPDATE bestellungen SET status = 'fertig' WHERE id = ? AND status != 'fertig'",
        (order_id,),
    )
    neu_uebergegangen = update_ergebnis.rowcount > 0
    kunde_id = row["kunde_id"]
    conn.commit()
    conn.close()

    # Treuezähler zählt nur beim echten Erst-Übergang (rowcount-Guard oben) und
    # nur für Bestellungen mit Kundenkonto - alte Gastbestellungen (kunde_id IS
    # NULL, vor Schritt 5) haben kein Konto, das zählen könnte.
    # treue_ereignis_eintragen() hat zusätzlich noch die UNIQUE-Constraint auf
    # treue_ereignisse.order_id als zweite, unabhängige Absicherung.
    if neu_uebergegangen and kunde_id is not None:
        treue_ereignis_eintragen(order_id, kunde_id)

    return {"status": "ok"}


# ===== KUNDENKONTEN: REGISTRIERUNG + E-MAIL-VERIFIZIERUNG =====
# Implementierungsschritte 2+3 (siehe Plan-Dokument): Registrierung mit
# Passwort-Hashing sowie E-Mail-Verifizierung über die bestehende Brevo-Integration.
# Noch KEIN Login/Logout, KEINE Session, KEINE Kundenoberfläche. /bestellen,
# /checkout-session, Dashboard, Treue- und Rabattlogik sind unverändert.


def erzeuge_verifikationstoken(kunde_id: int) -> str:
    """Erzeugt einen neuen, kryptographisch sicheren Verifikationstoken für den
    angegebenen Kunden. In der Datenbank (email_verifikationen.token) wird
    AUSSCHLIESSLICH der SHA-256-Hash des Tokens gespeichert, niemals der Token
    selbst - ein Lesezugriff auf die Datenbank allein reicht damit nicht aus, um
    eine E-Mail-Adresse zu verifizieren. Der Klartext-Token wird nur zurückgegeben,
    um ihn in den Verifikations-Link der E-Mail einzusetzen; er wird an keiner
    Stelle geloggt."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    jetzt = datetime.now(timezone.utc)
    ablauf = jetzt + VERIFIKATIONS_GUELTIGKEIT
    conn = get_db()
    conn.execute(
        """INSERT INTO email_verifikationen (kunde_id, token, erstellt_um, ablauf_um, verwendet)
           VALUES (?, ?, ?, ?, 0)""",
        (kunde_id, token_hash, jetzt.isoformat(), ablauf.isoformat()),
    )
    conn.commit()
    conn.close()
    return token


def sende_verifikations_email(empfaenger_email: str, vorname: str, token: str) -> None:
    """Verschickt die Verifikations-E-Mail über die bestehende sende_email()-Funktion
    (Brevo). Bewusst schlicht gehalten, keine Treue-/Rabatt-Werbung. Der Klartext-Token
    steckt nur im Link im Mailtext, nicht im Betreff - und wird von sende_email() im
    Fehlerfall nicht mitgeloggt (dort wird nur der Betreff bzw. die HTTP-Exception
    geloggt, niemals der Mailtext)."""
    # Schritt 6 (Kundenoberfläche): der Link zeigt jetzt auf eine kleine statische
    # Frontend-Seite (email-bestaetigt.html), die den Klick entgegennimmt und eine
    # vernünftige, zum Design passende Erfolgs-/Fehleranzeige zeigt. Diese Seite ruft
    # ihrerseits per fetch() GENAU denselben, unveränderten Backend-Endpunkt
    # GET /auth/verify?token=... auf - die eigentliche Verifikationslogik (Hash-Prüfung,
    # Ablauf, Einmalverwendung) bleibt vollständig unverändert und ausschließlich hier
    # im Backend.
    verifikations_link = f"{SITE_URL}/email-bestaetigt.html?token={token}"
    text = (
        f"Willkommen bei Pizzeria Pinocchio, {vorname}!\n\n"
        "Bitte bestätige deine E-Mail-Adresse, um dein Kundenkonto zu aktivieren:\n\n"
        f"E-Mail-Adresse bestätigen: {verifikations_link}\n\n"
        "Dieser Link ist 24 Stunden gültig.\n\n"
        "Falls du dich nicht bei Pizzeria Pinocchio registriert hast, kannst du diese "
        "E-Mail einfach ignorieren."
    )
    sende_email(empfaenger_email, "Bitte bestätige deine E-Mail-Adresse", text)


@app.post("/auth/register")
def auth_register(eingabe: KontoRegistrierung, request: Request):
    # Rate Limiting zuerst: reiner Spam-/Massen-Schutz nach IP, bevor ueberhaupt
    # irgendetwas geprueft oder in die DB geschrieben wird.
    ip = echte_client_ip(request)
    rate_limit_pruefen(f"register:ip:{ip}", REGISTER_RATE_LIMIT_IP_MAX, REGISTER_RATE_LIMIT_IP_FENSTER)
    rate_limit_ereignis_aufzeichnen(f"register:ip:{ip}")

    vorname = (eingabe.vorname or "").strip()
    nachname = (eingabe.nachname or "").strip()
    # E-Mail serverseitig normalisieren (trimmen + lowercase), damit dieselbe Adresse
    # nicht durch abweichende Schreibweise (Groß-/Kleinschreibung, Leerzeichen) mehrfach
    # registriert werden kann.
    email = (eingabe.email or "").strip().lower()
    passwort = eingabe.passwort or ""

    if not staging_zugang_erlaubt(email):
        raise HTTPException(status_code=403, detail="Die Registrierung ist aktuell auf ausgewählte Tester beschränkt.")

    if not vorname:
        raise HTTPException(status_code=400, detail="Bitte gib einen Vornamen an.")
    if len(vorname) > NAME_MAX_LAENGE:
        raise HTTPException(status_code=400, detail="Der Vorname ist zu lang.")
    if not nachname:
        raise HTTPException(status_code=400, detail="Bitte gib einen Nachnamen an.")
    if len(nachname) > NAME_MAX_LAENGE:
        raise HTTPException(status_code=400, detail="Der Nachname ist zu lang.")
    if not EMAIL_REGEX.match(email):
        raise HTTPException(status_code=400, detail="Bitte gib eine gültige E-Mail-Adresse an.")
    if len(email) > EMAIL_MAX_LAENGE:
        raise HTTPException(status_code=400, detail="Die E-Mail-Adresse ist zu lang.")
    if len(passwort) < 8:
        raise HTTPException(status_code=400, detail="Das Passwort muss mindestens 8 Zeichen lang sein.")

    conn = get_db()
    vorhanden = conn.execute("SELECT id FROM kunden WHERE email = ?", (email,)).fetchone()
    if vorhanden is not None:
        conn.close()
        raise HTTPException(status_code=400, detail="Diese E-Mail-Adresse ist bereits registriert.")

    # Passwort wird ausschließlich als bcrypt-Hash gespeichert, niemals im Klartext -
    # weder in der Datenbank noch in Logs oder der Antwort.
    passwort_hash = bcrypt.hashpw(passwort.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    try:
        cur = conn.execute(
            """INSERT INTO kunden (vorname, nachname, email, passwort_hash, email_verifiziert, erstellt_um)
               VALUES (?, ?, ?, ?, 0, ?)""",
            (vorname, nachname, email, passwort_hash, jetzt_iso()),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        # Absicherung gegen einen seltenen Wettlauf zwischen der obigen Prüfung und
        # diesem INSERT: die UNIQUE-Constraint auf kunden.email verhindert doppelte
        # Registrierungen auch dann zuverlässig.
        conn.close()
        raise HTTPException(status_code=400, detail="Diese E-Mail-Adresse ist bereits registriert.")

    neue_kunde_id = cur.lastrowid
    conn.close()

    # Verifikations-Token erzeugen (Hash in der DB, Klartext nur für den Mailversand)
    # und die Verifikations-Mail über die bestehende Brevo-Integration verschicken.
    token = erzeuge_verifikationstoken(neue_kunde_id)
    sende_verifikations_email(email, vorname, token)

    # Antwort enthält bewusst weder passwort_hash noch das Klartextpasswort noch
    # den Verifikationstoken.
    return {
        "status": "ok",
        "kunde_id": neue_kunde_id,
        "vorname": vorname,
        "nachname": nachname,
        "email": email,
        "email_verifiziert": False,
    }


class ErneutVerifizieren(BaseModel):
    email: str


@app.get("/auth/verify")
def auth_verify(token: str = ""):
    token = (token or "").strip()
    if not token:
        raise HTTPException(status_code=400, detail="Kein Verifikationstoken angegeben.")

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()

    conn = get_db()
    zeile = conn.execute(
        "SELECT * FROM email_verifikationen WHERE token = ?", (token_hash,)
    ).fetchone()

    if zeile is None:
        conn.close()
        raise HTTPException(status_code=400, detail="Ungültiger Verifikationslink.")

    if zeile["verwendet"]:
        conn.close()
        raise HTTPException(
            status_code=400,
            detail="Dieser Verifikationslink wurde bereits verwendet. Falls dein Konto "
            "noch nicht bestätigt ist, fordere über /auth/resend-verification einen "
            "neuen Link an.",
        )

    ablauf = datetime.fromisoformat(zeile["ablauf_um"])
    if datetime.now(timezone.utc) > ablauf:
        conn.close()
        raise HTTPException(
            status_code=400,
            detail="Dieser Verifikationslink ist abgelaufen. Bitte fordere über "
            "/auth/resend-verification einen neuen an.",
        )

    # Gültiger, noch nicht verwendeter, nicht abgelaufener Token: Kunde verifizieren
    # und den Token sofort als verbraucht markieren, damit er kein zweites Mal
    # funktioniert. Ist der Kunde (z.B. durch einen parallelen Request) bereits
    # verifiziert, ändert dieses UPDATE nichts an seinem Zustand - kein Schaden.
    conn.execute("UPDATE kunden SET email_verifiziert = 1 WHERE id = ?", (zeile["kunde_id"],))
    conn.execute("UPDATE email_verifikationen SET verwendet = 1 WHERE id = ?", (zeile["id"],))
    conn.commit()
    conn.close()

    return {"status": "ok", "message": "E-Mail-Adresse erfolgreich bestätigt."}


# Bewusst immer dieselbe neutrale Antwort - unabhängig davon, ob die E-Mail-Adresse
# überhaupt registriert, bereits verifiziert oder gerade zeitlich gesperrt ist. Das
# verhindert, dass über diesen Endpunkt E-Mail-Adressen oder Kontostatus erraten
# werden können (bewusste Erweiterung über die reinen Vorgaben hinaus, konsistent
# mit dem gleichen Prinzip bei /auth/register).
RESEND_NEUTRALE_ANTWORT = {
    "status": "ok",
    "message": "Falls ein noch nicht bestätigtes Konto mit dieser E-Mail-Adresse "
    "existiert, wurde soeben eine neue Bestätigungs-E-Mail verschickt.",
}


@app.post("/auth/resend-verification")
def auth_resend_verification(eingabe: ErneutVerifizieren, request: Request):
    # Zusaetzliches IP-Limit VOR der bestehenden, unveraenderten kontobezogenen
    # 60-Sekunden-Sperre (siehe RESEND_VERIFIKATION_SPERRE weiter unten) -
    # verhindert, dass eine IP viele verschiedene E-Mail-Adressen durchprobiert.
    ip = echte_client_ip(request)
    rate_limit_pruefen(f"resend:ip:{ip}", RESEND_RATE_LIMIT_IP_MAX, RESEND_RATE_LIMIT_IP_FENSTER)
    rate_limit_ereignis_aufzeichnen(f"resend:ip:{ip}")

    email = (eingabe.email or "").strip().lower()
    if not EMAIL_REGEX.match(email):
        raise HTTPException(status_code=400, detail="Bitte gib eine gültige E-Mail-Adresse an.")

    conn = get_db()
    kunde = conn.execute("SELECT * FROM kunden WHERE email = ?", (email,)).fetchone()

    # Kein Konto mit dieser E-Mail, oder Konto bereits verifiziert: nichts tun, aber
    # trotzdem die neutrale Erfolgsmeldung zurückgeben (siehe Kommentar oben).
    if kunde is None or kunde["email_verifiziert"]:
        conn.close()
        return RESEND_NEUTRALE_ANTWORT

    # Einfache zeitliche Sperre gegen unbegrenztes erneutes Anfordern: wurde erst vor
    # kurzem ein Token für dieses Konto erzeugt, wird still nichts weiter getan.
    letzter_versuch = conn.execute(
        "SELECT erstellt_um FROM email_verifikationen WHERE kunde_id = ? "
        "ORDER BY erstellt_um DESC LIMIT 1",
        (kunde["id"],),
    ).fetchone()
    if letzter_versuch is not None:
        letzter_zeitpunkt = datetime.fromisoformat(letzter_versuch["erstellt_um"])
        if datetime.now(timezone.utc) - letzter_zeitpunkt < RESEND_VERIFIKATION_SPERRE:
            conn.close()
            return RESEND_NEUTRALE_ANTWORT

    # Alle bisherigen, noch gültigen Tokens dieses Kunden unbrauchbar machen, bevor
    # ein neuer erzeugt wird - ein alter Link darf danach nicht mehr funktionieren.
    conn.execute(
        "UPDATE email_verifikationen SET verwendet = 1 WHERE kunde_id = ? AND verwendet = 0",
        (kunde["id"],),
    )
    conn.commit()
    conn.close()

    token = erzeuge_verifikationstoken(kunde["id"])
    sende_verifikations_email(kunde["email"], kunde["vorname"], token)

    return RESEND_NEUTRALE_ANTWORT


class KontoLogin(BaseModel):
    email: str
    passwort: str


@app.post("/auth/login")
def auth_login(eingabe: KontoLogin, response: Response, request: Request):
    email = (eingabe.email or "").strip().lower()
    passwort = eingabe.passwort or ""

    # Rate Limiting VOR der eigentlichen Pruefung: getrennt nach IP (viele
    # Konten von einer IP aus) und nach E-Mail (ein Konto von vielen IPs aus,
    # z.B. ein Botnetz). Beide Schluessel existieren unabhaengig voneinander -
    # eine Sperre des einen blockiert den jeweils anderen Schluessel nicht,
    # ein Login eines anderen Kontos oder von einer anderen IP bleibt also
    # moeglich. Gezaehlt werden unten AUSSCHLIESSLICH fehlgeschlagene Versuche,
    # ein korrekter Login belastet das Limit nicht.
    ip = echte_client_ip(request)
    rate_limit_pruefen(f"login:ip:{ip}", LOGIN_RATE_LIMIT_IP_MAX, LOGIN_RATE_LIMIT_IP_FENSTER)
    if email:
        rate_limit_pruefen(f"login:email:{email}", LOGIN_RATE_LIMIT_EMAIL_MAX, LOGIN_RATE_LIMIT_EMAIL_FENSTER)

    conn = get_db()
    kunde = conn.execute("SELECT * FROM kunden WHERE email = ?", (email,)).fetchone()

    # bcrypt wird in JEDEM Fall aufgerufen (auch bei unbekannter E-Mail, dann gegen
    # einen konstanten Dummy-Hash), damit die Antwortzeit nicht verrät, ob die
    # E-Mail-Adresse überhaupt registriert ist.
    zu_pruefender_hash = kunde["passwort_hash"] if kunde is not None else DUMMY_PASSWORT_HASH
    passwort_korrekt = bcrypt.checkpw(passwort.encode("utf-8"), zu_pruefender_hash.encode("utf-8"))

    # Ein gelöschtes Konto (siehe konto_account_loeschen()) hat ohnehin schon eine
    # anonymisierte E-Mail-Adresse, würde also normalerweise gar nicht mehr über
    # "email" gefunden - dieser Check ist nur eine zusätzliche Absicherung und
    # verrät bewusst nichts anderes als "falsche Zugangsdaten".
    if kunde is None or not passwort_korrekt or kunde["geloescht_um"]:
        conn.close()
        # Fehlgeschlagener Versuch: zaehlt sowohl fuer die IP als auch (falls
        # eine E-Mail angegeben wurde) fuer genau dieses Konto - unabhaengig
        # davon, ob die E-Mail ueberhaupt existiert (verraet also nichts).
        rate_limit_ereignis_aufzeichnen(f"login:ip:{ip}")
        if email:
            rate_limit_ereignis_aufzeichnen(f"login:email:{email}")
        # Bewusst dieselbe Fehlermeldung für "E-Mail unbekannt" und "Passwort falsch" -
        # unterscheidbare Meldungen würden verraten, welche E-Mail-Adressen registriert sind.
        raise HTTPException(status_code=401, detail="E-Mail oder Passwort ist falsch.")

    if not kunde["email_verifiziert"]:
        conn.close()
        # An dieser Stelle wurde das Passwort bereits erfolgreich geprüft - diese
        # spezifischere Meldung verrät also nichts zusätzlich über fremde Konten.
        raise HTTPException(
            status_code=403,
            detail="Bitte bestätige zuerst deine E-Mail-Adresse, bevor du dich anmeldest.",
        )

    token = secrets.token_urlsafe(32)
    jetzt = datetime.now(timezone.utc)
    laeuft_ab = jetzt + SESSION_GUELTIGKEIT
    try:
        conn.execute(
            "INSERT INTO sessions (token, kunde_id, erstellt_um, laeuft_ab_um) VALUES (?, ?, ?, ?)",
            (token, kunde["id"], jetzt.isoformat(), laeuft_ab.isoformat()),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        # Absicherung gegen einen (astronomisch unwahrscheinlichen) Token-Konflikt.
        conn.close()
        raise HTTPException(status_code=500, detail="Anmeldung fehlgeschlagen, bitte erneut versuchen.")
    conn.close()

    # HttpOnly + SameSite=Lax immer aktiv; Secure ist per .env steuerbar, damit lokale
    # Tests über HTTP weiterhin funktionieren (Browser verwerfen Secure-Cookies ohne HTTPS).
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=int(SESSION_GUELTIGKEIT.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=SESSION_COOKIE_SECURE,
        path="/",
    )

    # Antwort enthält bewusst weder passwort_hash noch den Session-Token (der steckt
    # ausschließlich im HttpOnly-Cookie, nicht im Body).
    return {
        "status": "ok",
        "kunde_id": kunde["id"],
        "vorname": kunde["vorname"],
        "nachname": kunde["nachname"],
        "email": kunde["email"],
        "telefon": kunde["telefon"],
        "email_verifiziert": bool(kunde["email_verifiziert"]),
        # Rein informativ fürs Frontend (Live-Vorschau im Warenkorb) - die
        # eigentliche Berechtigungsprüfung/Berechnung/Reservierung passiert
        # ausschließlich serverseitig in berechne_bestellung(), niemals anhand
        # dieser Felder. Ersetzt das bisherige 'neukundenrabatt_verfuegbar'.
        "treue_zaehler": kunde["treue_zaehler"],
        "treue_bonus_frei": treue_bonus_aktuell_frei(kunde),
    }


@app.get("/auth/me")
def auth_me(kunde: sqlite3.Row = Depends(pruefe_kunden_login)):
    return {
        "kunde_id": kunde["id"],
        "vorname": kunde["vorname"],
        "nachname": kunde["nachname"],
        "email": kunde["email"],
        "telefon": kunde["telefon"],
        "email_verifiziert": bool(kunde["email_verifiziert"]),
        "treue_zaehler": kunde["treue_zaehler"],
        "treue_bonus_frei": treue_bonus_aktuell_frei(kunde),
    }


@app.post("/auth/logout")
def auth_logout(request: Request, response: Response):
    # Bewusst OHNE pruefe_kunden_login-Dependency: Logout soll auch dann sauber mit
    # {"status":"ok"} durchlaufen, wenn gar keine (oder schon keine gültige) Session
    # mehr vorhanden ist - kein Fehler nötig, das Ziel (nicht eingeloggt sein) ist so
    # oder so erreicht.
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token:
        conn = get_db()
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        conn.commit()
        conn.close()

    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return {"status": "ok"}


# ===== KUNDENKONTO: AUSGEBAUTER KONTOBEREICH =====
# Übersicht, Meine Bestellungen, Treue & Rabatte, Persönliche Daten,
# Lieferadressen, Sicherheit, Einstellungen. Jeder Endpunkt hier ist
# ausschließlich über pruefe_kunden_login() abgesichert und bestimmt kunde_id
# ausschließlich aus der geprüften Session - niemals aus einem vom Client
# mitgeschickten Feld. "Treue & Rabatte" braucht keinen eigenen Endpunkt: die
# Zahlen (treue_zaehler, treue_bonus_frei) kommen unverändert aus /auth/me,
# die Konstanten (ONLINE_RABATT_PROZENT, TREUE_BONUS_PROZENT, TREUE_ZYKLUS)
# existieren im Frontend bereits seit der Warenkorb-Vorschau - es wird hier
# keine zweite Treuelogik gebaut, nur dieselben Werte im Kontobereich gezeigt.
# Die eigentliche Rabatt-/Treue-BERECHNUNG (berechne_bestellung(),
# treue_bonus_reservieren(), treue_ereignis_eintragen() usw.) wird von diesem
# Abschnitt nicht berührt.


class ProfilAktualisierung(BaseModel):
    vorname: str
    nachname: str
    telefon: Optional[str] = ""


class AdresseEingabe(BaseModel):
    strasse: str
    hausnummer: str
    plz: str
    ort: str
    zusatz: Optional[str] = ""


class PasswortAenderung(BaseModel):
    aktuelles_passwort: str
    neues_passwort: str
    neues_passwort_wiederholen: str


class KontoLoeschung(BaseModel):
    passwort: str


# TELEFON_REGEX ist jetzt zentral weiter oben definiert (direkt bei EMAIL_REGEX),
# damit sie sowohl hier (/konto/profil) als auch von /bestellen/
# /checkout-session verwendet werden kann (Security-Fix #4).


def bestellung_fuer_konto_darstellen(row: sqlite3.Row) -> dict:
    """Formt eine bestellungen-Zeile für die Anzeige im Kundenkonto auf -
    ausschließlich aus bereits serverseitig berechneten/gespeicherten Feldern
    (artikel_json, gesamt, online_rabatt_betrag, treue_rabatt_betrag, rabatt_typ).
    Es wird hier nichts neu berechnet, nur dargestellt."""
    return {
        "order_id": row["id"],
        "erstellt_um": row["erstellt_um"],
        "status": row["status"],
        "bestellart": row["bestellart"],
        "zahlung": row["zahlung"],
        "artikel": json.loads(row["artikel_json"]),
        "gesamt": row["gesamt"],
        "rabatt_typ": row["rabatt_typ"],
        "rabatt_betrag": row["rabatt_betrag"],
        "online_rabatt_betrag": row["online_rabatt_betrag"],
        "treue_rabatt_betrag": row["treue_rabatt_betrag"],
        "eta_minuten": row["eta_minuten"],
    }


# ===== ÜBERSICHT + MEINE BESTELLUNGEN =====
@app.get("/konto/bestellungen")
def konto_bestellungen(kunde: sqlite3.Row = Depends(pruefe_kunden_login)):
    # kunde_id kommt ausschließlich aus der geprüften Session - ein Kunde kann
    # auf diesem Weg niemals Bestellungen eines anderen Kontos sehen.
    # 'warte_auf_zahlung' wird bewusst ausgeblendet: das sind unbezahlte/
    # abgebrochene Stripe-Checkout-Versuche, keine tatsächlich aufgegebenen
    # Bestellungen (siehe auch dashboard_bestellungen(), das dieselben Zeilen
    # aus demselben Grund nie im Küchen-Dashboard zeigt).
    conn = get_db()
    rows = conn.execute(
        """SELECT * FROM bestellungen
           WHERE kunde_id = ? AND status != 'warte_auf_zahlung'
           ORDER BY erstellt_um DESC""",
        (kunde["id"],),
    ).fetchall()
    conn.close()
    return [bestellung_fuer_konto_darstellen(r) for r in rows]


# ===== PERSÖNLICHE DATEN =====
@app.post("/konto/profil")
def konto_profil_aktualisieren(eingabe: ProfilAktualisierung, kunde: sqlite3.Row = Depends(pruefe_kunden_login)):
    # E-Mail ist hier bewusst NICHT änderbar (siehe Projektvorgabe) - der
    # bestehende Verifikationsflow ist auf "Registrierung" zugeschnitten und
    # wird für eine spätere E-Mail-Änderung nicht einfach wiederverwendet, ohne
    # ihn eigens dafür zu prüfen/anzupassen. Das Frontend zeigt das E-Mail-Feld
    # deshalb als nicht editierbar mit Hinweistext an.
    vorname = (eingabe.vorname or "").strip()
    nachname = (eingabe.nachname or "").strip()
    telefon = (eingabe.telefon or "").strip()

    if not vorname:
        raise HTTPException(status_code=400, detail="Bitte gib einen Vornamen an.")
    if len(vorname) > NAME_MAX_LAENGE:
        raise HTTPException(status_code=400, detail="Der Vorname ist zu lang.")
    if not nachname:
        raise HTTPException(status_code=400, detail="Bitte gib einen Nachnamen an.")
    if len(nachname) > NAME_MAX_LAENGE:
        raise HTTPException(status_code=400, detail="Der Nachname ist zu lang.")
    if not TELEFON_REGEX.match(telefon):
        raise HTTPException(status_code=400, detail="Bitte gib eine gültige Telefonnummer an.")

    conn = get_db()
    conn.execute(
        "UPDATE kunden SET vorname = ?, nachname = ?, telefon = ? WHERE id = ?",
        (vorname, nachname, telefon, kunde["id"]),
    )
    conn.commit()
    conn.close()
    return {"status": "ok", "vorname": vorname, "nachname": nachname, "telefon": telefon}


# ===== LIEFERADRESSEN =====
# Reine Verwaltung/Anzeige im Kundenkonto - wird aktuell an keiner Stelle vom
# Bestellablauf (/bestellen, /checkout-session, liefergebiet_bestimmen())
# gelesen. Die bestehende Adressvalidierung/Liefergebiet-Logik beim
# tatsächlichen Bestellen bleibt dadurch vollständig unverändert.
def adresse_fuer_darstellung(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "strasse": row["strasse"],
        "hausnummer": row["hausnummer"],
        "plz": row["plz"],
        "ort": row["ort"],
        "zusatz": row["zusatz"],
        "ist_standard": bool(row["ist_standard"]),
    }


def adresse_eingabe_pruefen(eingabe: AdresseEingabe) -> tuple:
    strasse = (eingabe.strasse or "").strip()
    hausnummer = (eingabe.hausnummer or "").strip()
    plz = (eingabe.plz or "").strip()
    ort = (eingabe.ort or "").strip()
    zusatz = (eingabe.zusatz or "").strip()
    if not strasse:
        raise HTTPException(status_code=400, detail="Bitte gib eine Straße an.")
    if len(strasse) > ADRESSFELD_MAX_LAENGE:
        raise HTTPException(status_code=400, detail="Die Straße ist zu lang.")
    if not hausnummer:
        raise HTTPException(status_code=400, detail="Bitte gib eine Hausnummer an.")
    if len(hausnummer) > HAUSNUMMER_MAX_LAENGE:
        raise HTTPException(status_code=400, detail="Die Hausnummer ist zu lang.")
    if not plz:
        raise HTTPException(status_code=400, detail="Bitte gib eine Postleitzahl an.")
    if len(plz) > PLZ_MAX_LAENGE:
        raise HTTPException(status_code=400, detail="Die Postleitzahl ist zu lang.")
    if not ort:
        raise HTTPException(status_code=400, detail="Bitte gib einen Ort an.")
    if len(ort) > ORT_MAX_LAENGE:
        raise HTTPException(status_code=400, detail="Der Ort ist zu lang.")
    if len(zusatz) > ADRESSFELD_MAX_LAENGE:
        raise HTTPException(status_code=400, detail="Der Adresszusatz ist zu lang.")
    return strasse, hausnummer, plz, ort, zusatz


@app.get("/konto/adressen")
def konto_adressen_auflisten(kunde: sqlite3.Row = Depends(pruefe_kunden_login)):
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM kunden_adressen WHERE kunde_id = ? ORDER BY ist_standard DESC, erstellt_um ASC",
        (kunde["id"],),
    ).fetchall()
    conn.close()
    return [adresse_fuer_darstellung(r) for r in rows]


@app.post("/konto/adressen")
def konto_adresse_anlegen(eingabe: AdresseEingabe, kunde: sqlite3.Row = Depends(pruefe_kunden_login)):
    strasse, hausnummer, plz, ort, zusatz = adresse_eingabe_pruefen(eingabe)

    conn = get_db()
    # Die erste gespeicherte Adresse eines Kunden wird komfortabel automatisch
    # zur Standardadresse - danach muss das bewusst über "Als Standard setzen"
    # geändert werden.
    anzahl_vorhanden = conn.execute(
        "SELECT COUNT(*) c FROM kunden_adressen WHERE kunde_id = ?", (kunde["id"],)
    ).fetchone()["c"]
    ist_erste = anzahl_vorhanden == 0

    cur = conn.execute(
        """INSERT INTO kunden_adressen (kunde_id, strasse, hausnummer, plz, ort, zusatz, ist_standard, erstellt_um)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (kunde["id"], strasse, hausnummer, plz, ort, zusatz, 1 if ist_erste else 0, jetzt_iso()),
    )
    conn.commit()
    neue_id = cur.lastrowid
    zeile = conn.execute("SELECT * FROM kunden_adressen WHERE id = ?", (neue_id,)).fetchone()
    conn.close()
    return adresse_fuer_darstellung(zeile)


def konto_adresse_laden_oder_404(adresse_id: int, kunde_id: int, conn) -> sqlite3.Row:
    """Lädt eine Adresse NUR, wenn sie dem aktuell eingeloggten Kunden gehört -
    jeder andere Fall (nicht vorhanden ODER fremdes Konto) liefert bewusst
    identisch 404, damit nicht einmal verraten wird, ob die ID überhaupt
    existiert."""
    zeile = conn.execute(
        "SELECT * FROM kunden_adressen WHERE id = ? AND kunde_id = ?", (adresse_id, kunde_id)
    ).fetchone()
    if zeile is None:
        conn.close()
        raise HTTPException(status_code=404, detail="Adresse nicht gefunden.")
    return zeile


@app.post("/konto/adressen/{adresse_id}/aktualisieren")
def konto_adresse_aktualisieren(adresse_id: int, eingabe: AdresseEingabe, kunde: sqlite3.Row = Depends(pruefe_kunden_login)):
    strasse, hausnummer, plz, ort, zusatz = adresse_eingabe_pruefen(eingabe)
    conn = get_db()
    konto_adresse_laden_oder_404(adresse_id, kunde["id"], conn)
    conn.execute(
        "UPDATE kunden_adressen SET strasse = ?, hausnummer = ?, plz = ?, ort = ?, zusatz = ? WHERE id = ?",
        (strasse, hausnummer, plz, ort, zusatz, adresse_id),
    )
    conn.commit()
    zeile = conn.execute("SELECT * FROM kunden_adressen WHERE id = ?", (adresse_id,)).fetchone()
    conn.close()
    return adresse_fuer_darstellung(zeile)


@app.post("/konto/adressen/{adresse_id}/loeschen")
def konto_adresse_loeschen(adresse_id: int, kunde: sqlite3.Row = Depends(pruefe_kunden_login)):
    conn = get_db()
    zeile = konto_adresse_laden_oder_404(adresse_id, kunde["id"], conn)
    war_standard = bool(zeile["ist_standard"])
    conn.execute("DELETE FROM kunden_adressen WHERE id = ?", (adresse_id,))
    if war_standard:
        # Falls noch weitere Adressen übrig sind, wird komfortabel automatisch
        # eine davon neue Standardadresse - ein Kunde mit gespeicherten Adressen
        # soll nie "ganz ohne Standard" dastehen, ohne das selbst verursacht zu
        # haben.
        naechste = conn.execute(
            "SELECT id FROM kunden_adressen WHERE kunde_id = ? ORDER BY erstellt_um ASC LIMIT 1",
            (kunde["id"],),
        ).fetchone()
        if naechste is not None:
            conn.execute("UPDATE kunden_adressen SET ist_standard = 1 WHERE id = ?", (naechste["id"],))
    conn.commit()
    conn.close()
    return {"status": "ok"}


@app.post("/konto/adressen/{adresse_id}/standard")
def konto_adresse_als_standard(adresse_id: int, kunde: sqlite3.Row = Depends(pruefe_kunden_login)):
    conn = get_db()
    konto_adresse_laden_oder_404(adresse_id, kunde["id"], conn)
    # Erst alle Adressen dieses Kunden auf "nicht Standard" setzen, dann genau
    # diese eine auf Standard - so ist pro Kunde maximal eine Standardadresse
    # vorhanden, ohne dass dafür eine eigene UNIQUE-Constraint nötig wäre.
    conn.execute("UPDATE kunden_adressen SET ist_standard = 0 WHERE kunde_id = ?", (kunde["id"],))
    conn.execute("UPDATE kunden_adressen SET ist_standard = 1 WHERE id = ?", (adresse_id,))
    conn.commit()
    conn.close()
    return {"status": "ok"}


# ===== SICHERHEIT =====
@app.post("/konto/passwort")
def konto_passwort_aendern(eingabe: PasswortAenderung, response: Response, kunde: sqlite3.Row = Depends(pruefe_kunden_login)):
    # Rate Limiting nach Konto (kunde_id kommt bereits geprueft aus der Session -
    # der Endpunkt ist ohnehin nur eingeloggt erreichbar, ein IP-Limit bringt
    # hier keinen zusaetzlichen Nutzen). Zaehlt jeden Versuch, nicht nur
    # fehlgeschlagene - bremst sowohl reinen Spam als auch wiederholtes Raten
    # des aktuellen Passworts einer evtl. gekaperten Session.
    rate_limit_pruefen(
        f"passwort_aendern:konto:{kunde['id']}",
        PASSWORT_AENDERN_RATE_LIMIT_MAX,
        PASSWORT_AENDERN_RATE_LIMIT_FENSTER,
    )
    rate_limit_ereignis_aufzeichnen(f"passwort_aendern:konto:{kunde['id']}")

    aktuelles_passwort = eingabe.aktuelles_passwort or ""
    neues_passwort = eingabe.neues_passwort or ""
    neues_passwort_wiederholen = eingabe.neues_passwort_wiederholen or ""

    if not bcrypt.checkpw(aktuelles_passwort.encode("utf-8"), kunde["passwort_hash"].encode("utf-8")):
        raise HTTPException(status_code=400, detail="Das aktuelle Passwort ist nicht korrekt.")
    # Dieselbe Mindestregel wie bei der Registrierung (auth_register) - keine
    # zweite, abweichende Passwortregel.
    if len(neues_passwort) < 8:
        raise HTTPException(status_code=400, detail="Das neue Passwort muss mindestens 8 Zeichen lang sein.")
    if neues_passwort != neues_passwort_wiederholen:
        raise HTTPException(status_code=400, detail="Die neuen Passwörter stimmen nicht überein.")

    neuer_hash = bcrypt.hashpw(neues_passwort.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    conn = get_db()
    conn.execute("UPDATE kunden SET passwort_hash = ? WHERE id = ?", (neuer_hash, kunde["id"]))
    # Sinnvoller Umgang mit bestehenden Sessions: nach einer Passwortänderung
    # werden ALLE Sessions dieses Kunden beendet (auch die aktuell benutzte) -
    # keine Ausnahme "die eigene bleibt aktiv", das wäre eine unsichere
    # Abkürzung, falls das alte Passwort einem Angreifer bereits bekannt war.
    # Der Kunde muss sich danach einmal neu anmelden, überall.
    conn.execute("DELETE FROM sessions WHERE kunde_id = ?", (kunde["id"],))
    conn.commit()
    conn.close()

    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return {"status": "ok"}


@app.post("/konto/sessions/andere-abmelden")
def konto_andere_sessions_abmelden(request: Request, kunde: sqlite3.Row = Depends(pruefe_kunden_login)):
    # Meldet gezielt alle ANDEREN Sitzungen dieses Kontos ab (z. B. ein
    # vergessenes Gerät) - die aktuell benutzte Session (dieses Cookie) bleibt
    # bewusst erhalten, der Kunde muss sich hier also nicht selbst neu anmelden.
    aktueller_token = request.cookies.get(SESSION_COOKIE_NAME)
    conn = get_db()
    conn.execute(
        "DELETE FROM sessions WHERE kunde_id = ? AND token != ?",
        (kunde["id"], aktueller_token or ""),
    )
    conn.commit()
    conn.close()
    return {"status": "ok"}


# ===== EINSTELLUNGEN: KONTO LÖSCHEN =====
@app.post("/konto/account/loeschen")
def konto_account_loeschen(eingabe: KontoLoeschung, response: Response, kunde: sqlite3.Row = Depends(pruefe_kunden_login)):
    """Löscht das Konto durch ANONYMISIEREN, nicht durch physisches Entfernen der
    kunden-Zeile: bestellungen/treue_ereignisse/rabatt_reservierungen verweisen
    über kunde_id auf diese Zeile und sind abrechnungs-/buchhaltungsrelevante
    Datensätze, die dadurch nicht verwaist oder verloren gehen. Bereits
    bestehende Bestellungen behalten ihre damaligen name/telefon/email-Angaben
    unverändert (historische Momentaufnahme zum Zeitpunkt der Bestellung) -
    diese Funktion ändert ausschließlich die kunden-Zeile selbst."""
    if not bcrypt.checkpw((eingabe.passwort or "").encode("utf-8"), kunde["passwort_hash"].encode("utf-8")):
        raise HTTPException(status_code=400, detail="Das Passwort ist nicht korrekt.")

    anonyme_email = f"geloescht+{kunde['id']}+{secrets.token_hex(6)}@geloescht.invalid"
    unbrauchbarer_hash = bcrypt.hashpw(secrets.token_urlsafe(32).encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    conn = get_db()
    conn.execute(
        """UPDATE kunden
           SET vorname = 'Gelöschtes Konto', nachname = '', email = ?, telefon = '',
               passwort_hash = ?, geloescht_um = ?
           WHERE id = ?""",
        (anonyme_email, unbrauchbarer_hash, jetzt_iso(), kunde["id"]),
    )
    conn.execute("DELETE FROM sessions WHERE kunde_id = ?", (kunde["id"],))
    conn.execute("DELETE FROM kunden_adressen WHERE kunde_id = ?", (kunde["id"],))
    conn.commit()
    conn.close()

    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return {"status": "ok"}


# ===== AUTOMATISCHES OFFSITE-BACKUP (SQLite) =====
# Einmal taeglich wird ein konsistenter Snapshot der SQLite-Datenbank erstellt
# (ueber die eingebaute SQLite-Backup-API via conn.backup(), die - anders als
# ein einfaches Kopieren der Datei - auch bei gleichzeitigen Schreibzugriffen
# immer ein korrektes, nicht halb geschriebenes Abbild liefert), als ZIP
# komprimiert und per Brevo-E-Mail an die Absender-Adresse verschickt - bewusst
# AUSSERHALB der Render-Disk, damit ein Ausfall oder Verlust der Disk nicht
# automatisch auch die einzige Sicherung mitreisst.
#
# Vor dem Versand wird jedes Backup in einer komplett separaten temporaeren
# Datei wiederhergestellt und geprueft: PRAGMA integrity_check (SQLite prueft
# damit die komplette Datenbankstruktur auf Beschaedigung) UND ein Vergleich
# der Zeilenzahl jeder Tabelle gegen die Live-Datenbank. Schlaegt eine der
# beiden Pruefungen fehl, wird NICHTS verschickt, sondern nur geloggt - eine
# beschaedigte Sicherung waere schlimmer als keine, weil sie falsche
# Sicherheit vorgaukelt.
#
# Hinweis fuer spaeter, falls der Dienst je mit mehreren parallelen Worker-
# Prozessen laeuft: dieser einfache In-Prozess-Hintergrundthread wuerde dann
# pro Worker einmal laufen (mehrfacher Versand). Fuer den aktuellen Betrieb mit
# einem einzelnen Prozess ist das kein Problem.

BACKUP_EMPFAENGER_EMAIL = os.getenv("BACKUP_EMPFAENGER_EMAIL", MAIL_ABSENDER_ADRESSE)
BACKUP_INTERVALL_SEKUNDEN = int(os.getenv("BACKUP_INTERVALL_SEKUNDEN", str(24 * 60 * 60)))


def _tabellen_zeilenzahlen(db_pfad: str) -> dict:
    """Liefert {tabellenname: anzahl_zeilen} fuer alle echten Tabellen (ohne
    sqlite-interne Tabellen) - dient dem Vergleich Live-DB vs. wiederhergestelltes
    Backup."""
    conn = sqlite3.connect(db_pfad)
    try:
        tabellen = [
            zeile[0]
            for zeile in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        return {
            tabelle: conn.execute(f"SELECT COUNT(*) FROM {tabelle}").fetchone()[0]
            for tabelle in tabellen
        }
    finally:
        conn.close()


def erstelle_und_pruefe_backup() -> Optional[bytes]:
    """Erstellt einen konsistenten Snapshot der Live-Datenbank, prueft ihn in
    einer separaten temporaeren Datei auf Integritaet und darauf, dass alle
    Tabellen exakt dieselbe Zeilenzahl wie die Live-DB haben. Gibt die
    ZIP-komprimierten Rohdaten zurueck, oder None, wenn eine Pruefung
    fehlschlaegt (dann wird kein Backup verschickt)."""
    snapshot_pfad = tempfile.mktemp(suffix=".db", prefix="pinocchio-backup-")
    try:
        quelle = sqlite3.connect(DB_PFAD)
        ziel = sqlite3.connect(snapshot_pfad)
        try:
            quelle.backup(ziel)
        finally:
            ziel.close()
            quelle.close()

        restore_pfad = tempfile.mktemp(suffix=".db", prefix="pinocchio-restore-test-")
        try:
            shutil.copy(snapshot_pfad, restore_pfad)
            restore_conn = sqlite3.connect(restore_pfad)
            try:
                integritaet = restore_conn.execute("PRAGMA integrity_check;").fetchone()[0]
            finally:
                restore_conn.close()
            if integritaet != "ok":
                print("Backup-Integritaetspruefung fehlgeschlagen:", integritaet)
                return None

            live_zeilen = _tabellen_zeilenzahlen(DB_PFAD)
            restore_zeilen = _tabellen_zeilenzahlen(restore_pfad)
            if live_zeilen != restore_zeilen:
                print(
                    "Backup-Pruefung: Zeilenzahlen weichen ab - Live:",
                    live_zeilen,
                    "Wiederhergestellt:",
                    restore_zeilen,
                )
                return None
        finally:
            if os.path.exists(restore_pfad):
                os.remove(restore_pfad)

        with open(snapshot_pfad, "rb") as datei:
            rohdaten = datei.read()
        # Echtes ZIP-Archiv statt gzip: Brevo's Anhang-Upload akzeptiert laut
        # Dokumentation nur eine feste Liste bekannter Dateiendungen (u.a. zip,
        # aber kein gz) - ein roher gzip-Stream mit ".gz"-Endung wird von Brevo
        # mit "Unsupported file format: gz" abgelehnt.
        zip_puffer = io.BytesIO()
        with zipfile.ZipFile(zip_puffer, "w", zipfile.ZIP_DEFLATED) as zip_datei:
            zip_datei.writestr("bestellungen.db", rohdaten)
        return zip_puffer.getvalue()
    finally:
        if os.path.exists(snapshot_pfad):
            os.remove(snapshot_pfad)


def sende_backup_email(zip_daten: bytes) -> bool:
    """Verschickt das gezippte Backup als E-Mail-Anhang ueber Brevo.
    Ein fehlgeschlagener Versand wird nur geloggt, wirft keine Exception nach
    aussen (der Hintergrund-Thread soll dadurch nicht sterben)."""
    if not BACKUP_EMPFAENGER_EMAIL or not BREVO_API_KEY or not MAIL_ABSENDER_ADRESSE:
        print(
            "Backup-E-Mail nicht gesendet (BACKUP_EMPFAENGER_EMAIL/BREVO_API_KEY/"
            "MAIL_ABSENDER_ADRESSE fehlt in .env)"
        )
        return False
    heute_text = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    dateiname = f"pinocchio-backup-{heute_text}.zip"
    try:
        antwort = requests.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={
                "api-key": BREVO_API_KEY,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json={
                "sender": {"name": MAIL_ABSENDER_NAME, "email": MAIL_ABSENDER_ADRESSE},
                "to": [{"email": BACKUP_EMPFAENGER_EMAIL}],
                "subject": f"Pinocchio DB-Backup {heute_text}",
                "textContent": (
                    "Automatisches taegliches Datenbank-Backup im Anhang "
                    "(als ZIP komprimiert). Vor dem Versand erfolgreich auf "
                    "Integritaet geprueft (PRAGMA integrity_check + "
                    "Zeilenzahl-Abgleich)."
                ),
                "attachment": [
                    {
                        "name": dateiname,
                        "content": base64.b64encode(zip_daten).decode("ascii"),
                    }
                ],
            },
            timeout=20,
        )
        antwort.raise_for_status()
        return True
    except Exception as e:
        print("Backup-E-Mail-Versand fehlgeschlagen:", e)
        return False


def _taeglicher_backup_hintergrundlauf() -> None:
    while True:
        try:
            zip_daten = erstelle_und_pruefe_backup()
            if zip_daten is not None:
                erfolg = sende_backup_email(zip_daten)
                print(
                    "Taegliches Backup",
                    "erfolgreich versendet" if erfolg else "Versand fehlgeschlagen",
                    f"({len(zip_daten)} Bytes komprimiert)",
                )
            else:
                print("Taegliches Backup uebersprungen: Integritaetspruefung fehlgeschlagen")
        except Exception as e:
            print("Backup-Lauf fehlgeschlagen:", e)
        time.sleep(BACKUP_INTERVALL_SEKUNDEN)


threading.Thread(target=_taeglicher_backup_hintergrundlauf, daemon=True).start()