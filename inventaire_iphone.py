#!/usr/bin/env python3
"""Inventaire et contrôle de cohérence des applis d'un iPhone, en LECTURE SEULE.

À lancer sur l'ordinateur où l'iPhone est branché :

    python3 -m venv ~/venv-iphone
    ~/venv-iphone/bin/pip install pymobiledevice3
    ~/venv-iphone/bin/python inventaire_iphone.py

Premier passage : l'état relevé devient la référence (« avant »).
Passages suivants : comparaison avec la référence et avec le dernier passage.

Ce que le script ne fait jamais : installer, supprimer ou modifier une appli, une
donnée, un profil ou un réglage de l'iPhone. Il ne lit ni messages, ni photos, ni mots
de passe, ni contenu des applis. L'identifiant Apple, l'UDID, le numéro de série, le
nom de l'appareil et le numéro de téléphone ne sont ni affichés ni enregistrés.

Réseau : les identifiants des applis de l'App Store sont envoyés à itunes.apple.com
(Apple) pour comparer les versions. `--sans-store` coupe cet envoi.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import plistlib
import re
import ssl
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

UTC = timezone.utc
MO = 1000 * 1000
GO = 1000 * MO
GRAVITES = ["haute", "moyenne", "basse", "info"]
JOURS_CRASH = 30
SEUIL_CRASH = 3
MAX_CRASHS = 400
JOURS_SAUVEGARDE = 7

# Nom affiché exact -> identifiants officiels. Un nom identique sous un autre
# identifiant est signalé comme SUSPECT, jamais comme confirmé.
APPLIS_CONNUES = {
    "whatsapp": {"net.whatsapp.WhatsApp"},
    "whatsapp business": {"net.whatsapp.WhatsAppSMB"},
    "wa business": {"net.whatsapp.WhatsAppSMB"},
    "instagram": {"com.burbn.instagram"},
    "facebook": {"com.facebook.Facebook"},
    "messenger": {"com.facebook.Messenger"},
    "telegram": {"ph.telegra.Telegraph"},
    "signal": {"org.whispersystems.signal"},
    "tiktok": {"com.zhiliaoapp.musically"},
    "snapchat": {"com.toyopagroup.picaboo"},
    "youtube": {"com.google.ios.youtube"},
    "gmail": {"com.google.Gmail"},
    "google maps": {"com.google.Maps"},
    "chrome": {"com.google.chrome.ios"},
    "spotify": {"com.spotify.client"},
    "netflix": {"com.netflix.Netflix"},
    "uber": {"com.ubercab.UberClient"},
    "paypal": {"com.yourcompany.PPClient"},
    "x": {"com.atebits.Tweetie2"},
    "linkedin": {"com.linkedin.LinkedIn"},
    "discord": {"com.hammerandchisel.discord"},
    "waze": {"com.waze.iphone"},
    "outlook": {"com.microsoft.Office.Outlook"},
    "teams": {"com.microsoft.skype.teams"},
    "chatgpt": {"com.openai.chat"},
    "claude": {"com.anthropic.claude"},
}

# Familles de fonctions, reconnues sur le nom et l'identifiant.
FONCTIONS = {
    "VPN": r"\bvpn\b|nordvpn|expressvpn|surfshark|protonvpn|cyberghost|wireguard|openvpn",
    "Nettoyeur / antivirus": r"\bclean(er|up)?\b|nettoy|antivirus|mobile security|booster",
    "Navigateur": r"\bchrome\b|firefox|\bbrave\b|\bopera\b|duckduckgo|microsoft edge|msedge|ecosia|navigateur|\bbrowser\b",
    "Lecteur de QR codes": r"\bqr\b|qrcode|qr code|barcode",
    "Scanner de documents": r"scanner|camscan|adobe scan|genius scan",
    "Lampe torche": r"flashlight|lampe|torche",
    "Calculatrice": r"calculat",
    "Météo": r"m[ée]t[ée]o|weather",
    "Codes à deux facteurs": r"authenticator|\bauthy\b|\b2fa\b|\botp\b",
    "Mots de passe": r"1password|bitwarden|dashlane|lastpass|keepass|proton ?pass|password manager",
    "Messagerie électronique": r"gmail|outlook|proton ?mail|spark ?mail|yahoo mail|\bmail\b",
    "Clavier": r"keyboard|clavier|gboard|swiftkey",
    "Cartes et navigation": r"google maps|\bwaze\b|citymapper|\bplans\b|maps\.me|organic maps|\bmappy\b",
    "Notes": r"evernote|onenote|google keep|\bnotes?\b|notion|\bbear\b",
    "Stockage en ligne": r"dropbox|google drive|onedrive|\bmega\b|pcloud|\bkdrive\b",
}

AUTORISATIONS = {
    "NSCameraUsageDescription": "appareil photo",
    "NSMicrophoneUsageDescription": "micro",
    "NSContactsUsageDescription": "contacts",
    "NSCalendarsUsageDescription": "calendriers",
    "NSCalendarsFullAccessUsageDescription": "calendriers (accès complet)",
    "NSRemindersUsageDescription": "rappels",
    "NSRemindersFullAccessUsageDescription": "rappels (accès complet)",
    "NSPhotoLibraryUsageDescription": "photos",
    "NSLocationWhenInUseUsageDescription": "position (appli ouverte)",
    "NSLocationAlwaysUsageDescription": "position (permanente)",
    "NSLocationAlwaysAndWhenInUseUsageDescription": "position (permanente)",
    "NSHealthShareUsageDescription": "lecture Santé",
    "NSHealthUpdateUsageDescription": "écriture Santé",
    "NSUserTrackingUsageDescription": "suivi publicitaire",
    "NSBluetoothAlwaysUsageDescription": "Bluetooth",
    "NSLocalNetworkUsageDescription": "réseau local",
    "NSMotionUsageDescription": "mouvements et forme",
    "NSSpeechRecognitionUsageDescription": "reconnaissance vocale",
    "NSHomeKitUsageDescription": "Maison",
    "NSFaceIDUsageDescription": "Face ID",
    "NSAppleMusicUsageDescription": "médiathèque",
}
SENSIBLES = {"contacts", "micro", "calendriers", "calendriers (accès complet)", "lecture Santé",
             "écriture Santé", "position (permanente)", "Maison", "appareil photo", "photos"}
# Pour ces fonctions simples, seules les autorisations listées paraissent justifiées.
ATTENDUES = {
    "Lampe torche": {"appareil photo"},
    "Calculatrice": {"appareil photo", "photos"},
    "Météo": {"position (permanente)"},
    "Lecteur de QR codes": {"appareil photo", "photos", "contacts"},
    "Clavier": {"micro", "contacts"},
    "Nettoyeur / antivirus": {"photos", "contacts"},
    "VPN": set(),
}
ATTENDUES_JEUX = {"micro", "appareil photo", "photos"}
GENRES_VOLUMINEUX = {"Games", "Music", "Entertainment", "Photo & Video", "Navigation",
                     "Social Networking", "Books", "Education", "Jeux", "Musique",
                     "Divertissement", "Photo et vidéo", "Réseaux sociaux", "Livres", "Éducation"}

CHEMIN_STOCKAGE = "Réglages > Général > Stockage iPhone"
CHEMIN_VPN = "Réglages > Général > VPN et gestion de l’appareil"


# ---------------------------------------------------------------- utilitaires

def maintenant():
    return datetime.now(UTC)


def masquer(texte):
    """Retire les adresses électroniques (un certificat de développeur peut en porter une)."""
    if texte is None:
        return None
    return re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "<adresse masquée>", str(texte))


def iso(valeur):
    if isinstance(valeur, datetime):
        if valeur.tzinfo is None:
            valeur = valeur.replace(tzinfo=UTC)
        return valeur.astimezone(UTC).isoformat(timespec="seconds")
    return None


def lire_date(texte):
    if not texte:
        return None
    try:
        d = datetime.fromisoformat(str(texte).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def taille(octets):
    if octets is None:
        return "non lisible"
    if octets >= GO:
        return f"{octets / GO:.1f} Go".replace(".", ",")
    return f"{octets / MO:.0f} Mo"


def normaliser(texte):
    t = unicodedata.normalize("NFKD", texte or "")
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", t.lower())).strip()


def cle_version(version):
    """Tuple comparable, ou None si la version n'est pas purement numérique."""
    if not version or not re.fullmatch(r"\d+(\.\d+)*", str(version).strip()):
        return None
    parts = [int(p) for p in str(version).strip().split(".")]
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


# ------------------------------------------------------------------ collecte

def source_appli(app, meta, profils):
    """Déduit la source de la signature. Rend (source, preuve)."""
    if app.get("ApplicationType") == "System":
        return "Apple (système)", "ApplicationType=System"
    signataire = str(app.get("SignerIdentity") or "")
    preuve = f"SignerIdentity={masquer(signataire) or 'absent'}"
    if "TestFlight" in signataire or meta.get("sourceApp") == "com.apple.TestFlight":
        return "TestFlight", preuve
    if signataire == "Apple iPhone OS Application Signing":
        return "App Store", preuve
    droits = app.get("Entitlements") or {}
    app_id = droits.get("application-identifier", "")
    profil = next((p for p in profils if profil_couvre(p, app_id)), None)
    if re.match(r"(Apple Development|iPhone Developer)", signataire) or droits.get("get-task-allow"):
        return "Développement / sideload", preuve
    if profil and profil["entreprise"]:
        return "Profil d’entreprise", preuve + f" ; profil « {profil['nom']} »"
    if re.match(r"(Apple Distribution|iPhone Distribution)", signataire):
        return "Distribution hors App Store (ad hoc ou entreprise)", preuve
    return "Indéterminée", preuve


def profil_couvre(profil, app_id):
    motif = profil.get("app_id") or ""
    if not motif or not app_id:
        return False
    return app_id.startswith(motif[:-1]) if motif.endswith("*") else motif == app_id


def lire_metadonnees_store(brut):
    """iTunesMetadata contient aussi l'identifiant Apple : seuls ces champs sont gardés."""
    if isinstance(brut, (bytes, bytearray)):
        try:
            brut = plistlib.loads(bytes(brut))
        except Exception:
            return {}
    if not isinstance(brut, dict):
        return {}
    champs = ("itemId", "artistName", "itemName", "genre", "sourceApp", "bundleShortVersionString")
    return {c: brut[c] for c in champs if isinstance(brut.get(c), (str, int))}


def resumer_appli(bundle, app, meta, profils):
    source, preuve = source_appli(app, meta, profils)
    droits = app.get("Entitlements") or {}
    return {
        "bundle": bundle,
        # Certains noms contiennent des caractères de direction invisibles.
        "nom": re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069]", "", str(
            app.get("CFBundleDisplayName") or app.get("CFBundleName") or bundle)).strip() or bundle,
        "version": app.get("CFBundleShortVersionString") or app.get("CFBundleVersion"),
        "build": app.get("CFBundleVersion"),
        "editeur": meta.get("artistName"),
        "signataire": masquer(app.get("SignerIdentity")),
        "equipe": app.get("TeamIdentifier") or droits.get("com.apple.developer.team-identifier"),
        "app_id": droits.get("application-identifier"),
        "source": source,
        "source_preuve": preuve,
        "store_id": meta.get("itemId"),
        "genre": meta.get("genre"),
        "ios_min": app.get("MinimumOSVersion"),
        "taille_appli": app.get("StaticDiskUsage"),
        "taille_donnees": app.get("DynamicDiskUsage"),
        "dechargee": bool(app.get("IsDemotedApp")),
        "autorisations": sorted({nom for cle, nom in AUTORISATIONS.items() if cle in app}),
        "arriere_plan": sorted(str(m) for m in (app.get("UIBackgroundModes") or [])),
    }


def resumer_profil_approvisionnement(plist):
    from cryptography import x509

    expirations = []
    for der in plist.get("DeveloperCertificates") or []:
        try:
            cert = x509.load_der_x509_certificate(bytes(der))
            fin = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after
            expirations.append(iso(fin))
        except Exception:
            continue
    droits = plist.get("Entitlements") or {}
    return {
        "uuid": plist.get("UUID"),
        "nom": masquer(plist.get("Name")),
        "equipe": masquer(plist.get("TeamName")),
        "app_id": droits.get("application-identifier"),
        "expire": iso(plist.get("ExpirationDate")),
        "certificats_expirent": sorted(e for e in expirations if e),
        "entreprise": bool(plist.get("ProvisionsAllDevices")),
    }


def date_sauvegarde(valeur):
    if isinstance(valeur, datetime):
        return iso(valeur)
    if isinstance(valeur, (int, float)) and valeur > 0:  # secondes depuis 2001
        return iso(datetime(2001, 1, 1, tzinfo=UTC) + timedelta(seconds=valeur))
    return None


async def lire_crashs(lockdown):
    """Lit seulement la première ligne (en-tête) des rapports .ips, jamais leur contenu."""
    from pymobiledevice3.services.crash_reports import CrashReportsManager

    limite = datetime.now() - timedelta(days=JOURS_CRASH)
    compte = defaultdict(lambda: {"nombre": 0, "dernier": None, "versions": set(), "nom": None,
                                  "exemple": None})
    illisibles = lus = 0
    async with CrashReportsManager(lockdown) as gestion:
        chemins = [c for c in await gestion.ls("/", depth=2) if c.endswith((".ips", ".ips.synced"))]
        dates = {}
        for c in chemins:
            m = re.search(r"(\d{4}-\d{2}-\d{2})-\d{6}", c)
            if m and datetime.strptime(m.group(1), "%Y-%m-%d") >= limite:
                dates[c] = m.group(1)
        recents = sorted(dates, key=dates.get, reverse=True)
        for c in recents[:MAX_CRASHS]:
            try:
                poignee = await gestion.afc.fopen(c, "r")
                try:
                    debut = await gestion.afc.fread(poignee, 4096)
                finally:
                    await gestion.afc.fclose(poignee)
                entete = json.loads(debut.split(b"\n", 1)[0].decode("utf-8", "replace"))
            except Exception:
                illisibles += 1
                continue
            lus += 1
            # 309 et 109 : plantage d'une appli. Les autres types ne sont pas des plantages.
            if str(entete.get("bug_type")) not in ("309", "109"):
                continue
            cle = entete.get("bundleID") or entete.get("app_name") or entete.get("name") or "?"
            e = compte[cle]
            e["nombre"] += 1
            e["nom"] = entete.get("app_name") or entete.get("name")
            if e["dernier"] is None or dates[c] > e["dernier"]:
                e["dernier"], e["exemple"] = dates[c], c
            if entete.get("app_version"):
                e["versions"].add(str(entete["app_version"]))
    return {
        "periode_jours": JOURS_CRASH, "rapports_recents": len(recents), "rapports_lus": lus,
        "illisibles": illisibles, "non_examines": max(0, len(recents) - MAX_CRASHS),
        "par_appli": {k: {**v, "versions": sorted(v["versions"])} for k, v in compte.items()},
    }


async def collecter(udid=None, jumeler=False):
    from pymobiledevice3 import usbmux
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.installation_proxy import InstallationProxyService
    from pymobiledevice3.services.misagent import MisagentService
    from pymobiledevice3.services.mobile_config import MobileConfigService

    appareils = await usbmux.list_devices()
    series = sorted({a.serial for a in appareils})
    if not series:
        raise SystemExit(
            "Aucun iPhone détecté. Branche-le en USB, déverrouille-le, et vérifie que le câble\n"
            "transmet les données. Sous Windows, installe « Appareils Apple » (Microsoft Store) ;\n"
            "sous Linux, le paquet usbmuxd.")
    if len(series) > 1 and not udid:
        raise SystemExit("Plusieurs appareils sont reliés. Relance avec --udid :\n  " + "\n  ".join(series))

    lockdown = await create_using_usbmux(serial=udid or series[0], autopair=jumeler, pair_timeout=60)
    if not lockdown.paired:
        await lockdown.close()
        raise SystemExit(
            "L’iPhone est détecté mais pas jumelé. Déverrouille-le, relance avec --jumeler, touche\n"
            "« Se fier » dans l’alerte « Se fier à cet ordinateur ? », puis saisis le code de l’iPhone.")

    erreurs = {}

    async def essayer(section, coro):
        try:
            return await asyncio.wait_for(coro, 240)
        except Exception as e:  # une section illisible ne doit pas bloquer les autres
            erreurs[section] = masquer(f"{type(e).__name__}: {e}")[:300]
            return None

    async def applis_brutes():
        async with InstallationProxyService(lockdown) as s:
            apps = await s.get_apps(application_type="Any")
            for bundle, tailles in (await s.lookup({
                    "ApplicationType": "Any",
                    "ReturnAttributes": ["CFBundleIdentifier", "StaticDiskUsage", "DynamicDiskUsage",
                                         "IsDemotedApp"]}) or {}).items():
                apps.setdefault(bundle, {}).update(tailles)
            return apps

    async def metadonnees():
        async with InstallationProxyService(lockdown) as s:
            r = await s.lookup({"ApplicationType": "User",
                                "ReturnAttributes": ["CFBundleIdentifier", "iTunesMetadata"]}) or {}
            return {b: lire_metadonnees_store(a.get("iTunesMetadata")) for b, a in r.items()}

    async def approvisionnement():
        async with MisagentService(lockdown) as s:
            return [resumer_profil_approvisionnement(p.plist) for p in await s.copy_all()]

    async def configuration():
        async with MobileConfigService(lockdown) as s:
            liste = await s.get_profile_list()
        metas = liste.get("ProfileMetadata") or {}
        return [{
            "identifiant": i,
            "nom": masquer((metas.get(i) or {}).get("PayloadDisplayName")),
            "organisation": masquer((metas.get(i) or {}).get("PayloadOrganization")),
            "suppression_interdite": bool((metas.get(i) or {}).get("PayloadRemovalDisallowed")),
        } for i in liste.get("OrderedIdentifiers") or list(metas)]

    async def supervision():
        async with MobileConfigService(lockdown) as s:
            c = await s.get_cloud_configuration() or {}
        return {"supervise": bool(c.get("IsSupervised")), "organisation": masquer(c.get("OrganizationName")),
                "url_mdm_presente": bool(c.get("ConfigurationURL"))}

    async def stockage():
        d = await lockdown.get_value("com.apple.disk_usage") or {}
        return {"total": d.get("TotalDiskCapacity"), "libre": d.get("AmountDataAvailable"),
                "libre_avec_purgeable": d.get("TotalDataAvailable")}

    async def sauvegarde():
        d = await lockdown.get_value("com.apple.mobile.backup") or {}
        return {"icloud_active": d.get("CloudBackupEnabled"),
                "icloud_derniere": date_sauvegarde(d.get("LastCloudBackupDate")),
                "ordinateur_derniere": date_sauvegarde(d.get("LastiTunesBackupDate")),
                "ordinateur_chiffree": d.get("WillEncrypt")}

    try:
        valeurs = await lockdown.get_value() or {}
        profils = await essayer("profils_approvisionnement", approvisionnement())
        brutes = await essayer("applis", applis_brutes())
        metas = await essayer("metadonnees_store", metadonnees()) or {}
        inventaire = {
            "date": iso(maintenant()),
            "appareil": {
                "empreinte": hashlib.sha256((udid or series[0]).encode()).hexdigest()[:12],
                "modele": lockdown.display_name or valeurs.get("ProductType"),
                "type": valeurs.get("ProductType"),
                "ios": valeurs.get("ProductVersion"),
                "build": valeurs.get("BuildVersion"),
                "stockage": await essayer("stockage", stockage()),
                "sauvegarde": await essayer("sauvegarde", sauvegarde()),
            },
            "applis": {b: resumer_appli(b, a, metas.get(b, {}), profils or [])
                       for b, a in sorted((brutes or {}).items())},
            "profils_approvisionnement": profils,
            "profils_configuration": await essayer("profils_configuration", configuration()),
            "supervision": await essayer("supervision", supervision()),
            "crashs": await essayer("crashs", lire_crashs(lockdown)),
        }
    finally:
        await lockdown.close()
    if "applis" in erreurs:
        raise SystemExit(f"La liste des applis n’a pas pu être lue : {erreurs['applis']}\n"
                         "Laisse l’iPhone déverrouillé et relance.")
    inventaire["illisible"] = erreurs
    return inventaire


# ------------------------------------------------------------------ App Store

def contexte_https():
    """Python de python.org sur macOS n'a pas toujours de certificats racine : ajoute ceux de certifi."""
    contexte = ssl.create_default_context()
    try:
        import certifi
        contexte.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    return contexte


def interroger_store(parametres):
    url = "https://itunes.apple.com/lookup?" + urllib.parse.urlencode(parametres)
    for essai in range(3):
        try:
            with urllib.request.urlopen(url, timeout=20, context=contexte_https()) as r:
                return json.load(r).get("results", [])
        except urllib.error.HTTPError as e:
            if e.code not in (403, 429, 500, 502, 503) or essai == 2:
                raise
            time.sleep(5 * (essai + 1))
    return []


def completer_store(inventaire, pays):
    """Ajoute la fiche App Store. store = dict (trouvée), False (introuvable), None (non vérifié)."""
    applis = [a for a in inventaire["applis"].values() if a["source"] == "App Store"]
    for a in applis:
        a["store"] = None
    avec_id = [a for a in applis if a["store_id"]]
    try:
        for i in range(0, len(avec_id), 100):
            lot = avec_id[i:i + 100]
            ids = ",".join(str(a["store_id"]) for a in lot)
            fiches = {r.get("trackId"): r for r in
                      interroger_store({"id": ids, "country": pays, "entity": "software"})}
            for a in lot:
                a["store"] = fiches.get(a["store_id"]) or False
        for a in applis:
            if a["store"] is None:
                r = interroger_store({"bundleId": a["bundle"], "country": pays})
                a["store"] = r[0] if r else False
    except Exception as e:
        inventaire["illisible"]["app_store"] = f"{type(e).__name__}: {e}"[:300]
    for a in applis:
        if a["store"]:
            s = a["store"]
            a["store"] = {"version": s.get("version"), "ios_min": s.get("minimumOsVersion"),
                          "vendeur": s.get("sellerName"), "editeur": s.get("artistName"),
                          "bundle": s.get("bundleId"), "maj": s.get("currentVersionReleaseDate"),
                          "genre": s.get("primaryGenreName"), "url": s.get("trackViewUrl")}
            a["editeur"] = a["editeur"] or a["store"]["editeur"]
            a["genre"] = a["store"]["genre"] or a["genre"]
    inventaire["pays_store"] = pays


# -------------------------------------------------------------------- analyse

def analyser(inv):
    constats = []

    def ajouter(section, code, titre, gravite, confirme, preuve, correction):
        constats.append({"code": code, "section": section, "titre": titre, "gravite": gravite,
                         "statut": "confirmé" if confirme else "suspect",
                         "preuve": preuve, "correction": correction})

    now = maintenant()
    applis = inv["applis"]
    tierces = [a for a in applis.values() if a["source"] != "Apple (système)"]
    ios = cle_version(inv["appareil"]["ios"])
    profils = inv["profils_approvisionnement"] or []
    supprimer = f"{CHEMIN_STOCKAGE} > {{}} > Supprimer l’app"

    # Sauvegarde
    s = inv["appareil"]["sauvegarde"]
    if s is not None:
        dates = [d for d in map(lire_date, (s["icloud_derniere"], s["ordinateur_derniere"])) if d]
        if not dates or now - max(dates) > timedelta(days=JOURS_SAUVEGARDE):
            vu = iso(max(dates)) if dates else "aucune date lisible"
            ajouter("sauvegarde", "SAUVEGARDE", "Pas de sauvegarde récente visible", "haute", bool(dates),
                    f"domaine com.apple.mobile.backup : dernière sauvegarde {vu}",
                    "À faire avant toute correction : Réglages > [ton nom] > iCloud > Sauvegarde iCloud > "
                    "Sauvegarder maintenant, ou Finder / Appareils Apple > Sauvegarder.")

    # Versions et présence sur l'App Store
    for a in tierces:
        st = a.get("store")
        if st is False:
            ajouter("app_store", f"RETIREE:{a['bundle']}", f"{a['nom']} : introuvable sur l’App Store",
                    "moyenne", False,
                    f"itunes.apple.com/lookup, pays={inv.get('pays_store')} : aucun résultat pour {a['bundle']}",
                    "Retirée, réservée à un autre pays, ou non répertoriée. Cherche-la dans App Store > "
                    "[photo de profil] > Apps ; si elle n’y est plus, prévois une remplaçante. Une appli "
                    "retirée ne se réinstalle pas toujours après suppression.")
        elif st:
            ici, la = cle_version(a["version"]), cle_version(st["version"])
            if ici is not None and la is not None and la > ici:
                mini = cle_version(st["ios_min"])
                bloquee = bool(ios and mini and mini > ios)
                preuve = f"installée {a['version']} ; App Store {st['version']} (iOS {st['ios_min']} minimum)"
                if bloquee:
                    ajouter("app_store", f"IOS_TROP_ANCIEN:{a['bundle']}",
                            f"{a['nom']} : mise à jour impossible avec cet iOS", "moyenne", True,
                            preuve + f" ; iPhone sous iOS {inv['appareil']['ios']}",
                            "Réglages > Général > Mise à jour logicielle, puis App Store > [photo de profil].")
                else:
                    ajouter("app_store", f"MAJ:{a['bundle']}", f"{a['nom']} : mise à jour disponible",
                            "basse", True, preuve,
                            f"App Store > [photo de profil] > {a['nom']} > Mettre à jour.")
            if st["bundle"] and st["bundle"].lower() != a["bundle"].lower():
                ajouter("app_store", f"BUNDLE_STORE:{a['bundle']}", f"{a['nom']} : identifiant différent de la fiche",
                        "haute", False, f"installée {a['bundle']} ; fiche App Store {st['bundle']}",
                        "Vérifie l’éditeur sur la fiche App Store avant de continuer à l’utiliser.")
            maj = lire_date(st["maj"])
            if maj and now - maj > timedelta(days=3 * 365):
                ajouter("app_store", f"ABANDON:{a['bundle']}", f"{a['nom']} : plus de mise à jour depuis {maj.year}",
                        "basse", True, f"currentVersionReleaseDate={st['maj']}",
                        "Appli sans doute abandonnée : à remplacer si elle gère des données sensibles.")

    # Doublons
    par_nom = defaultdict(list)
    for a in tierces:
        par_nom[normaliser(a["nom"])].append(a)
    for nom, groupe in par_nom.items():
        if nom and len(groupe) > 1:
            ajouter("applis", "DOUBLON:" + "+".join(sorted(a["bundle"] for a in groupe)),
                    f"Même nom : {groupe[0]['nom']}", "moyenne", True,
                    "identifiants : " + ", ".join(a["bundle"] for a in groupe),
                    "Garde celle que tu utilises. " + supprimer.format("l’autre"))
    fonctions = defaultdict(list)
    fonctions_de = defaultdict(set)
    for a in tierces:
        texte = f"{a['nom']} {a['bundle'].replace('.', ' ')}".lower()
        for f, motif in FONCTIONS.items():
            if re.search(motif, texte):
                fonctions[f].append(a)
                fonctions_de[a["bundle"]].add(f)
    for f, groupe in fonctions.items():
        if len(groupe) > 1:
            ajouter("applis", f"FONCTION:{f}:" + "+".join(sorted(a["bundle"] for a in groupe)),
                    f"{len(groupe)} applis semblent faire la même chose : {f}", "info", False,
                    "d’après le nom : " + ", ".join(
                        f"{a['nom']} ({taille((a['taille_appli'] or 0) + (a['taille_donnees'] or 0))})"
                        for a in groupe),
                    "À toi de voir si tu te sers de chacune. " + supprimer.format("[appli]"))

    # Signatures, sources, imitations
    for a in tierces:
        hors_store = a["source"] not in ("App Store", "TestFlight")
        if hors_store:
            ajouter("applis", f"SOURCE:{a['bundle']}", f"{a['nom']} : installée hors App Store",
                    "moyenne" if a["source"] != "Indéterminée" else "basse", a["source"] != "Indéterminée",
                    f"source « {a['source']} » ; {a['source_preuve']}",
                    f"Si tu ne la reconnais pas : {CHEMIN_VPN} pour voir le développeur, puis "
                    + supprimer.format(a["nom"]))
            siens = [p for p in profils if profil_couvre(p, a["app_id"])]
            fins = [d for d in (lire_date(p["expire"]) for p in siens) if d]
            if fins and max(fins) < now:
                ajouter("profils_approvisionnement", f"SIGNATURE:{a['bundle']}", f"{a['nom']} : signature expirée",
                        "moyenne", True, f"profil d’approvisionnement expiré le {max(fins):%d/%m/%Y}",
                        "Réinstalle-la depuis sa source d’origine, ou supprime-la : " + supprimer.format(a["nom"]))
        officiels = APPLIS_CONNUES.get(normaliser(a["nom"]))
        if officiels and a["bundle"] not in officiels:
            ajouter("applis", f"IMITATION:{a['bundle']}", f"{a['nom']} : nom connu, identifiant inattendu",
                    "haute" if hors_store else "moyenne", False,
                    f"identifiant {a['bundle']} ; attendu {', '.join(sorted(officiels))} ; "
                    f"éditeur {a['editeur'] or 'non lisible'}",
                    "N’y saisis aucun mot de passe avant d’avoir vérifié l’éditeur sur l’App Store.")
        elif a["editeur"] and not hors_store:
            vendeur = (a.get("store") or {}).get("vendeur") or ""
            mots = {m for m in normaliser(f"{a['editeur']} {vendeur} {a['nom']}").split() if len(m) >= 3}
            compact = re.sub(r"[^a-z0-9]", "", a["bundle"].lower())
            if mots and not any(m in compact for m in mots):
                ajouter("app_store", f"EDITEUR:{a['bundle']}", f"{a['nom']} : identifiant sans lien visible avec l’éditeur",
                        "info", False, f"identifiant {a['bundle']} ; éditeur « {a['editeur']} »",
                        "Fréquent après un rachat ou un changement de nom. Rien à faire si tu reconnais l’éditeur.")

    # Profils, supervision, restes
    app_ids = [a["app_id"] for a in applis.values() if a["app_id"]]
    for p in profils:
        if not any(profil_couvre(p, i) for i in app_ids):
            ajouter("profils_approvisionnement", f"RESTE_PROFIL:{p['uuid']}",
                    f"Profil de signature sans appli : {p['nom']}", "basse", True,
                    f"app-id {p['app_id']} ; équipe {p['equipe']} ; expire {p['expire']}",
                    f"Reste d’une appli désinstallée. {CHEMIN_VPN} s’il y apparaît ; sinon il est sans effet. "
                    "Peut être retiré depuis l’ordinateur, avec ton accord.")
    for p in inv["profils_configuration"] or []:
        ajouter("profils_configuration", f"PROFIL:{p['identifiant']}", f"Profil de configuration : {p['nom']}",
                "haute", False,
                f"GetProfileList : {p['identifiant']} ; organisation {p['organisation'] or 'non indiquée'} ; "
                f"suppression {'interdite' if p['suppression_interdite'] else 'permise'}",
                "Un profil peut imposer un VPN, un certificat ou une gestion à distance. Normal s’il vient de ton "
                f"employeur, école ou opérateur ; sinon {CHEMIN_VPN} > [profil] > Supprimer le profil.")
    sup = inv["supervision"]
    if sup and (sup["supervise"] or sup["url_mdm_presente"]):
        ajouter("supervision", "SUPERVISION", "iPhone supervisé ou inscrit à une gestion à distance", "haute", True,
                f"GetCloudConfiguration : supervisé={sup['supervise']} ; organisation {sup['organisation']}",
                "Attendu pour un appareil professionnel ou scolaire. Sinon, contacte l’organisation nommée.")
    for a in tierces:
        if a["dechargee"]:
            ajouter("applis", f"DECHARGEE:{a['bundle']}", f"{a['nom']} : appli déchargée, données conservées",
                    "info", True, f"IsDemotedApp ; données {taille(a['taille_donnees'])}",
                    "Touche son icône pour la réinstaller, ou " + supprimer.format(a["nom"]))

    # Données volumineuses
    for a in tierces:
        d, p = a["taille_donnees"] or 0, a["taille_appli"] or 0
        if d >= 2 * GO or (d >= 500 * MO and d >= 10 * max(p, 1)):
            attendu = a["genre"] in GENRES_VOLUMINEUX
            ajouter("applis", f"DONNEES:{a['bundle']}", f"{a['nom']} : {taille(d)} de données",
                    "info" if attendu else "basse", False,
                    f"DynamicDiskUsage={d} ; appli {taille(p)} ; catégorie {a['genre'] or 'inconnue'} "
                    "(l’usage réel n’est pas lisible par USB)",
                    f"Vide le cache ou les téléchargements dans l’appli, sinon {CHEMIN_STOCKAGE} > {a['nom']}.")

    # Plantages
    crashs = inv["crashs"] or {"par_appli": {}}
    for cle, c in crashs["par_appli"].items():
        a = applis.get(cle)
        nom = a["nom"] if a else (c["nom"] or cle)
        if c["nombre"] >= SEUIL_CRASH:
            ajouter("crashs", f"CRASH:{cle}", f"{nom} : {c['nombre']} plantages en {JOURS_CRASH} jours",
                    "moyenne" if c["nombre"] < 10 else "haute", True,
                    f"en-têtes .ips (bug_type 309/109), dernier : {c['exemple']} ; "
                    f"versions {', '.join(c['versions']) or '?'}",
                    "Mets l’appli et iOS à jour, puis redémarre l’iPhone. Si cela continue, réinstalle l’appli "
                    "après avoir vérifié que ses données sont synchronisées.")
        if a is None and cle.count(".") >= 2 and not cle.startswith("com.apple."):
            ajouter("crashs", f"RESTE_CRASH:{cle}", f"Journaux d’un composant absent de l’inventaire : {nom}",
                    "info", False, f"{c['exemple']} ; {cle} absent de la liste des applis",
                    "Appli désinstallée ou extension d’une appli. iOS purge ces journaux lui-même.")

    # Autorisations
    for a in tierces:
        demandees = set(a["autorisations"]) & SENSIBLES
        simples = [ATTENDUES[f] for f in fonctions_de[a["bundle"]] if f in ATTENDUES]
        if simples:
            admis = set().union(*simples)
            motif = ", ".join(sorted(f for f in fonctions_de[a["bundle"]] if f in ATTENDUES))
        elif a["genre"] in ("Games", "Jeux"):
            admis, motif = ATTENDUES_JEUX, "jeu"
        else:
            continue
        trop = demandees - admis
        if trop:
            # La catégorie « jeu » vient de l'App Store : sans lui, ce constat n'est pas revérifié.
            ajouter("app_store" if motif == "jeu" else "applis", f"AUTORISATIONS:{a['bundle']}",
                    f"{a['nom']} : autorisations sans rapport évident", "moyenne", False,
                    f"Info.plist déclare {', '.join(sorted(trop))} ; fonction supposée : {motif} "
                    "(déclarée ne veut pas dire accordée)",
                    f"Réglages > Apps > {a['nom']} (ou Réglages > {a['nom']} avant iOS 18) : "
                    "désactive ce qui ne te sert pas.")

    constats.sort(key=lambda c: (GRAVITES.index(c["gravite"]), c["statut"] != "confirmé", c["titre"]))
    return constats


# ---------------------------------------------------------------- comparaison

def comparer(ancien, nouveau):
    a, n = ancien["applis"], nouveau["applis"]
    ca = {c["code"]: c for c in ancien["constats"]}
    cn = {c["code"]: c for c in nouveau["constats"]}
    illisibles = set(nouveau["illisible"])
    disparus = [c for k, c in ca.items() if k not in cn]
    return {
        "depuis": ancien["date"],
        "ajoutees": sorted(set(n) - set(a)),
        "retirees": sorted(set(a) - set(n)),
        "versions": {b: (a[b]["version"], n[b]["version"]) for b in sorted(set(a) & set(n))
                     if a[b]["version"] != n[b]["version"]},
        "nouveaux": [c for k, c in cn.items() if k not in ca],
        # Une section illisible aujourd'hui ne prouve pas qu'un problème est réglé.
        "resolus": [c for c in disparus if c["section"] not in illisibles],
        "non_reverifies": [c for c in disparus if c["section"] in illisibles],
    }


# -------------------------------------------------------------------- rapport

def cellule(v):
    return str(v if v not in (None, "") else "—").replace("|", "\\|").replace("\n", " ")


def rapport(inv, avant, dernier, decisions):
    ap, st, sv = inv["appareil"], inv["appareil"]["stockage"] or {}, inv["appareil"]["sauvegarde"] or {}
    tierces = [a for a in inv["applis"].values() if a["source"] != "Apple (système)"]
    l = ["# Rapport iPhone", "",
         f"Relevé du {inv['date']} (UTC), en lecture seule.", "",
         "## Appareil", "",
         f"- Modèle : {ap['modele']} ({ap['type']})",
         f"- iOS : {ap['ios']} ({ap['build']})",
         f"- Stockage : {taille(st.get('libre'))} libres sur {taille(st.get('total'))} "
         f"({taille(st.get('libre_avec_purgeable'))} en comptant ce qu’iOS peut purger)",
         f"- Dernière sauvegarde iCloud : {sv.get('icloud_derniere') or 'date non lisible'}",
         f"- Dernière sauvegarde sur ordinateur : {sv.get('ordinateur_derniere') or 'date non lisible'}", ""]

    l += ["## Avant / après", ""]
    if avant:
        c = comparer(avant, inv)
        noms = lambda bundles, src: ", ".join(src["applis"][b]["nom"] for b in bundles) or "aucune"
        l += [f"Référence : relevé du {c['depuis']}.", "",
              "| | Avant | Après |", "|---|---|---|",
              f"| Applis hors système | {sum(a['source'] != 'Apple (système)' for a in avant['applis'].values())} | {len(tierces)} |",
              f"| Incohérences | {len(avant['constats'])} | {len(inv['constats'])} |",
              f"| Espace libre | {taille((avant['appareil']['stockage'] or {}).get('libre'))} | {taille(st.get('libre'))} |", "",
              f"- Applis ajoutées : {noms(c['ajoutees'], inv)}",
              f"- Applis retirées : {noms(c['retirees'], avant)}",
              "- Versions changées : " + ("; ".join(
                  f"{inv['applis'][b]['nom']} {x} → {y}" for b, (x, y) in c["versions"].items()) or "aucune"), "",
              "### Incohérences qui ont disparu", ""]
        l += [f"- {x['titre']} (`{x['code']}`)" for x in c["resolus"]] or ["Aucune."]
        if c["non_reverifies"]:
            l += ["", "### Non revérifiées, car la section était illisible cette fois", ""]
            l += [f"- {x['titre']} (`{x['code']}`)" for x in c["non_reverifies"]]
    else:
        l += ["Premier relevé : il sert de référence. Aucune correction n’a encore été faite."]
    l += [""]

    if dernier:
        nouveaux = comparer(dernier, inv)["nouveaux"]
        l += [f"## Nouveau depuis le dernier passage ({dernier['date']})", ""]
        l += [f"- **{x['gravite']}**, {x['statut']} : {x['titre']}" for x in nouveaux] or ["Rien de nouveau."]
        l += [""]

    l += ["## Actions restantes, par priorité", ""]
    restants = [c for c in inv["constats"] if c["code"] not in decisions]
    for g in GRAVITES:
        groupe = [c for c in restants if c["gravite"] == g]
        if groupe:
            l += [f"### Gravité {g} ({len(groupe)})", ""]
            for c in groupe:
                l += [f"- **{c['titre']}** ({c['statut']})", f"  - Preuve : {c['preuve']}",
                      f"  - Correction : {c['correction']}", f"  - Code : `{c['code']}`"]
            l += [""]
    if not restants:
        l += ["Aucune.", ""]
    laisses = [c for c in inv["constats"] if c["code"] in decisions]
    if laisses:
        l += ["## Laissé en l’état sur ta décision", ""] + [f"- {c['titre']} (`{c['code']}`)" for c in laisses] + [""]

    l += ["## Inventaire", "",
          "| Appli | Identifiant | Version | App Store | Éditeur | Signataire | Source | Appli | Données |",
          "|---|---|---|---|---|---|---|---|---|"]
    for a in sorted(tierces, key=lambda a: a["nom"].lower()):
        s = a.get("store")
        store = s["version"] if s else ("introuvable" if s is False else "non vérifié")
        l.append("| " + " | ".join(map(cellule, (
            a["nom"], a["bundle"], a["version"], store, a["editeur"], a["signataire"], a["source"],
            taille(a["taille_appli"]), taille(a["taille_donnees"])))) + " |")
    systeme = sorted((a for a in inv["applis"].values() if a["source"] == "Apple (système)"),
                     key=lambda a: a["nom"].lower())
    l += ["", f"### Applis et composants Apple ({len(systeme)})", "",
          "| Appli | Identifiant | Version | Appli | Données |", "|---|---|---|---|---|"]
    l += ["| " + " | ".join(map(cellule, (a["nom"], a["bundle"], a["version"], taille(a["taille_appli"]),
                                          taille(a["taille_donnees"])))) + " |" for a in systeme]

    l += ["", "## Ce qui n’a pas pu être lu", ""]
    l += [f"- {section} : {e}" for section, e in inv["illisible"].items()]
    cr = inv["crashs"]
    if cr:
        l += [f"- Journaux de crash : {cr['rapports_lus']} lus sur {cr['rapports_recents']} récents, "
              f"{cr['illisibles']} illisibles, {cr['non_examines']} non examinés. Les journaux qu’iOS n’a pas encore "
              "transférés n’y sont pas."]
    l += ["- iOS ne donne pas par USB : les autorisations réellement accordées, le temps d’utilisation des applis "
          "ni le contenu détaillé des profils. Voir Réglages > Confidentialité et sécurité, et Réglages > Temps d’écran.",
          "- Les fonctions communes, imitations et autorisations sont déduites du nom et de l’identifiant : "
          "elles restent des soupçons à vérifier.", ""]
    return "\n".join(l)


# ----------------------------------------------------------------- lancement

def lire_json(chemin):
    return json.loads(chemin.read_text(encoding="utf-8")) if chemin.exists() else None


def ecrire_prive(chemin, texte):
    fd = os.open(chemin, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(texte)


def principal(argv=None):
    p = argparse.ArgumentParser(description="Inventaire en lecture seule des applis d’un iPhone.")
    p.add_argument("--udid", help="appareil à examiner si plusieurs sont reliés")
    p.add_argument("--jumeler", action="store_true", help="demander le jumelage (alerte « Se fier » sur l’iPhone)")
    p.add_argument("--pays", default="fr", help="pays de l’App Store (défaut : fr)")
    p.add_argument("--sans-store", action="store_true", help="ne rien envoyer à itunes.apple.com")
    p.add_argument("--dossier", type=Path, default=Path.cwd(), help="où écrire le rapport")
    p.add_argument("--nouvelle-reference", action="store_true", help="remplacer l’état « avant » par ce relevé")
    p.add_argument("--laisser", action="append", default=[], metavar="CODE",
                   help="noter qu’une incohérence est laissée en l’état (répétable)")
    o = p.parse_args(argv)

    try:
        import pymobiledevice3  # noqa: F401
    except ImportError:
        raise SystemExit("pymobiledevice3 manque. Installe-le : python3 -m pip install pymobiledevice3")

    from pymobiledevice3.exceptions import ConnectionFailedToUsbmuxdError, PyMobileDevice3Exception
    try:
        inv = asyncio.run(collecter(o.udid, o.jumeler))
    except ConnectionFailedToUsbmuxdError:
        raise SystemExit("Le service USB d’Apple ne répond pas sur cet ordinateur. macOS : il est intégré, "
                         "redémarre le Mac.\nWindows : installe et ouvre « Appareils Apple » (Microsoft Store). "
                         "Linux : installe et démarre usbmuxd.")
    except PyMobileDevice3Exception as e:
        raise SystemExit(f"Connexion à l’iPhone impossible : {type(e).__name__} {masquer(e)}\n"
                         "Déverrouille-le, garde l’écran allumé, touche « Se fier » si l’alerte s’affiche, "
                         "puis relance.")
    if o.sans_store:
        inv["illisible"]["app_store"] = "non interrogé (--sans-store)"
    else:
        completer_store(inv, o.pays)
    inv["constats"] = analyser(inv)

    etat = o.dossier / f"etat-iphone-{inv['appareil']['empreinte']}"
    etat.mkdir(parents=True, exist_ok=True)
    f_ref, f_der, f_dec = etat / "reference.json", etat / "dernier.json", etat / "decisions.json"
    avant, dernier = lire_json(f_ref), lire_json(f_der)
    decisions = sorted(set(lire_json(f_dec) or []) | set(o.laisser))
    ecrire_prive(f_dec, json.dumps(decisions, ensure_ascii=False, indent=1))
    contenu = json.dumps(inv, ensure_ascii=False, indent=1)
    if avant is None or o.nouvelle_reference:
        ecrire_prive(f_ref, contenu)
        avant = None
    f_rapport = o.dossier / "rapport-iphone.md"
    ecrire_prive(f_rapport, rapport(inv, avant, dernier, decisions))
    ecrire_prive(f_der, contenu)

    n = Counter(c["gravite"] for c in inv["constats"] if c["code"] not in decisions)
    print(f"{inv['appareil']['modele']}, iOS {inv['appareil']['ios']} : {len(inv['applis'])} applis et composants.")
    print("À traiter : " + ", ".join(f"{n[g]} {g}" for g in GRAVITES))
    if dernier:
        nouveaux = comparer(dernier, inv)["nouveaux"]
        print(f"Nouveau depuis le dernier passage : {len(nouveaux)}")
        for c in nouveaux:
            print(f"  [{c['gravite']}, {c['statut']}] {c['titre']}")
    if inv["illisible"]:
        print("Non lu :")
        for section, erreur in inv["illisible"].items():
            print(f"  {section} : {erreur}")
    print(f"Rapport : {f_rapport}")


if __name__ == "__main__":
    principal()
