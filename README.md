# inventaire-des-applis-iphone

Relève par USB les applis, profils et journaux de crash d'un iPhone, signale les incohérences et compare avec le passage précédent. Le script est en lecture seule : il ne modifie rien sur l'iPhone.

Il a été testé avec un appareil simulé, pas encore avec un véritable iPhone.

## Installation

Il faut Python 3.9 ou plus récent, sur l'ordinateur où l'iPhone se branche.

- **Windows** : installe aussi « Appareils Apple » depuis le Microsoft Store.
- **Linux** : installe aussi le paquet `usbmuxd`.

### macOS ou Linux

```sh
git clone https://github.com/nlarelle-ctrl/inventaire-des-applis-iphone.git
cd inventaire-des-applis-iphone
python3 -m venv .venv
.venv/bin/pip install pymobiledevice3
```

### Windows (PowerShell)

```powershell
git clone https://github.com/nlarelle-ctrl/inventaire-des-applis-iphone.git
cd inventaire-des-applis-iphone
py -m venv .venv
.venv\Scripts\pip install pymobiledevice3
```

## Utilisation

1. Branche l'iPhone en USB et déverrouille-le.
2. Si l'alerte « Se fier à cet ordinateur ? » s'affiche, touche **Se fier**, puis saisis le code de l'iPhone.
3. Lance le script :

   ```sh
   .venv/bin/python inventaire_iphone.py
   ```

   Sous Windows : `.venv\Scripts\python inventaire_iphone.py`

Si le script répond que l'iPhone n'est pas jumelé, relance-le avec `--jumeler`.

Le premier passage sert de référence ; les suivants signalent ce qui est nouveau ou réglé.

| Option | Effet |
|---|---|
| `--jumeler` | Demande le jumelage avec l'iPhone |
| `--sans-store` | N'envoie rien à Apple ; les versions ne sont pas comparées |
| `--pays fr` | Pays de l'App Store (`fr` par défaut) |
| `--laisser CODE` | Note qu'une incohérence est laissée en l'état |
| `--nouvelle-reference` | Remplace l'état de référence par ce relevé |
| `--udid UDID` | Choisit l'appareil si plusieurs sont reliés |

## Données personnelles

Le script ne lit ni messages, ni photos, ni mots de passe. Il écrit `rapport-iphone.md` et un dossier `etat-iphone-…`, qui contiennent la liste de tes applis : git les ignore, ne les publie pas.

Sauf avec `--sans-store`, les identifiants des applis de l'App Store sont envoyés à `itunes.apple.com` pour comparer les versions.
