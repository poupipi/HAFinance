# HAFinance Android App (`.apk`)

Application Android native légère en Kotlin pour accéder à ton instance **HAFinance** (`/m/`) sur réseau local ou via WireGuard.

## Fonctionnalités
- **Configuration serveur au 1er lancement** (URL stockée uniquement sur ton téléphone, test `/api/health` intégré)
- **Interface mobile-first `/m/`** : statut des comptes, recherche instantanée de transactions (filtres 1-tap, catégories, Amazon, notes, références SEPA), suivi des actions & ETF, immobilier & abonnements
- **Verrouillage biométrique Android** optionnel (empreinte digitale / visage / code appareil)
- **Intégration Android native** : bouton Retour, *pull-to-refresh*, ouverture des liens produits Amazon dans le navigateur/l'app Amazon, téléchargement direct des sauvegardes `.db`

## Obtenir l'APK (compilé automatiquement)
1. Va dans l'onglet **Actions** du dépôt GitHub → workflow **Build Android APK**.
2. Ouvre le dernier run vert → section **Artifacts** → télécharge **`HAFinance-android-apk`** (ou depuis la page **Releases** sur un tag `v*`).
3. Décompresse et installe **`HAFinance-android.apk`** sur ton téléphone Android.
4. Au premier lancement, entre l'URL de ton serveur HAFinance (ex. `http://192.168.x.x:8099`), teste la connexion, puis enregistre !
