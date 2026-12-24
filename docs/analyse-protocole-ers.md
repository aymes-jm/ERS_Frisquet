# Analyse des sources techniques — Frisquet Eco Radio System (ERS)

## 1. Objet et périmètre

Cette note synthétise les données publiques disponibles sur le protocole **Frisquet Eco Radio System (ERS)** utilisé par les chaudières Frisquet d'avant 2012, en particulier l'**Hydromotrix**. L'objectif final est de **monitorer les commandes radio envoyées par le boîtier satellite (thermostat) vers la chaudière**.

Points de périmètre importants :

- **ERS « historique »** : bande 433 MHz, modulation OOK/ASK, codage Manchester différentiel. C'est le sujet de cette note.
- **ERS Visio** (à partir de 2012 environ) : bande **868,96 MHz**, modulation **FSK**, protocole différent et chiffré. Projets associés : `FreedomNX/OpenFrisio`, `AymericP31/FrisquetVisio`. **Non compatible** avec le matériel ERS 433 MHz et hors périmètre.
- Les projets **Frisquet Connect** (`TheGui01/...`, `pat89330/frisquet`, etc.) passent par l'API cloud et ne concernent pas la radio ERS.

---

## 2. Synthèse exécutive

Ce qu'il faut retenir :

1. **Fréquence réelle : 433,42 MHz (433,425 MHz)**, et **pas 433,92 MHz**. C'est confirmé par le wiki de ChristopheHD (RFLink dédié 433,42 MHz) et les retours du forum Domoticz. Un récepteur 433,92 MHz fonctionne mal ou pas du tout.
2. **Couche physique** : OOK/ASK, codage **Manchester différentiel** (transition au milieu du bit = `1`, pas de transition = `0`), demi-bit de **825 µs**, débit ≈ **606 bit/s**. Bit-stuffing : un `0` est inséré après cinq `1` consécutifs.
3. **Un échange = 3 trames consécutives** de **16 octets** (même structure que le protocole Vaillant CalorMatic VRT340f documenté par Kainhofer), séparées d'environ **33 ms**, chaque trame durant environ **215 ms**.
4. **Contenu décodé** : identifiant de chaudière (2 octets), numéro de trame (0, 1, 2), **mode de fonctionnement** (0 = réduit/éco, 3 = confort, 4 = hors gel), **consigne de chauffe en % (0 à 100)**, et un **checksum 16 bits** sur 2 octets.
5. **Checksum** : `octets 13–14 = complément à 2 sur 16 bits de la somme des octets 4 à 12` (poids fort en octet 13, poids faible en octet 14).
6. **Le protocole est non chiffré et non authentifié** : n'importe quel émetteur connaissant l'ID de la chaudière peut lui envoyer des consignes. C'est ce qui est exploité par tous les projets de pilotage.
7. **Deux voies réalistes pour monitorer** :
   - **Écoute RF passive avec un RTL-SDR** accordé à 433,42 MHz en AM/OOK. Le décodeur `vaillant_vrt340f` déjà présent dans `rtl_433` reconnaît la même structure de trame, moyennant quelques adaptations pour exposer le mode et le numéro de trame.
   - **Écoute filaire du signal démodulé** sur le fil jaune du récepteur TDA5200 de la chaudière (sortie TTL 5 V). C'est la méthode la plus fiable et la plus éprouvée (Arduino/ESP32 + code de décodage existant), mais elle nécessite d'ouvrir le récepteur/la chaudière.
8. Les sources historiques contiennent plusieurs **erreurs ou ambiguïtés** qu'il faut connaître (alignement d'un bit dans l'article d'origine, rôle de l'octet 10, plage du bit-stuffing, octet final `0x00` vs `0x80`). Elles sont détaillées en section 7.

---

## 3. Sources analysées

| Source | Type | Apport principal | Limites / remarques |
|---|---|---|---|
| [Kainhofer — Vaillant VRT340f, partie 1](http://wiki.kainhofer.com/hardware/vaillantvrt340f) | Documentation reverse engineering | Couche physique, Manchester différentiel, bit-stuffing, trame 16 octets | Fait sur Vaillant en 868 MHz ; Frisquet réutilise la même structure |
| [Kainhofer — partie 2 (protocole)](http://wiki.kainhofer.com/hardware/vaillantvrt340f_protocol) | Spécification de trame | Champs, checksum, mode chauffage, trames spéciales 21 octets (appairage) | Quelques champs restent inconnus (`00 20 00`) |
| [rtl_433 — `vaillant_vrt340f.c`](https://github.com/merbanan/rtl_433/blob/master/src/devices/vaillant_vrt340f.c) | Implémentation de référence | Décodeur OOK_PULSE_DMC, checksum, champs ; sert de base pour un décodeur SDR | Décodeur nommé Vaillant ; champs « water » et « mode » inadaptés à Frisquet ; pas de décodeur Frisquet dédié |
| [Antoine Grall — Décodage Frisquet ERS](https://antoinegrall.wordpress.com/decodage-frisquet-ers/) | Premier reverse engineering FR | Mise en évidence des 3 trames, du Manchester différentiel, du bit-stuffing, sketch Arduino | **Décalage d'un bit** dans les octets publiés, interprétation erronée de l'octet 10, plage de bit-stuffing inexacte |
| [etimou/frisquet-arduino](https://github.com/etimou/frisquet-arduino) | Code Arduino (decode / command / MQTT) | Alignement corrigé (`00 00 7E ...`), checksum 16 bits correct, pilotage testé sur **Hydromotrix** | Premier décodeur publié avec l'ancien alignement ; voir corrections du 5 déc. 2020 sur le forum Domoticz |
| [philippemezzadri/frisquet-esphome](https://github.com/philippemezzadri/frisquet-esphome) | Composants ESPHome maintenus | Implémentation complète et documentée (émission, réception indirecte, mode test, appairage), calibration Hydromotrix/Hydroconfort | Ne décode pas les trames RF reçues : il remplace le récepteur et émet vers la chaudière |
| [celariss/frisquet_boiler_thermostat](https://github.com/celariss/frisquet_boiler_thermostat) | Variante ESPHome | Confirme la structure de trame et l'émission | Variante PID, pas orientée écoute |
| [ChristopheHD/frisquet-arduino](https://github.com/ChristopheHD/frisquet-arduino) + wiki | Fork RFLink / transceiver | Confirme **433,42 MHz**, fournit décodeurs/émetteurs pour RFLink et transceiver Aurel | Bug d'affichage de l'ID dans le sketch transceiver ; nécessite matériel 433,42 MHz |
| [Forum HACF — Pilotage Chaudière Frisquet ERS via ESPHome](https://forum.hacf.fr/t/pilotage-chaudiere-frisquet-eco-radio-system-via-esphome/10151) | Retours de terrain (2022–2026) | Trames réelles, IDs multiples (voisins), alimentation ESP, test/appairage, calibration | Beaucoup de messages hors protocole ; quelques cas de satellites plus récents au timing différent |
| [Forum Domoticz — Régulation chaudière Frisquet ERS](https://easydomoticz.com/forum/viewtopic.php?t=1486) | Fil historique (2020–2022) | Confirmations fréquence 433,42 MHz, checksum, retours RFLink/ESP, calibration | Très long (50 pages), informations dispersées |
| [OpenFrisio](https://github.com/FreedomNX/OpenFrisio) | Projet Visio | Montre le protocole **Visio** (FSK 868,96 MHz) | **Hors périmètre ERS** ; à ne pas confondre |

---

## 4. Couche physique

### 4.1 Radio

- **Fréquence** : **433,425 MHz** (souvent notée 433,42 MHz). À ne pas confondre avec 433,92 MHz.
- **Modulation** : OOK/ASK (tout ou rien), démodulée en AM.
- **Récepteur côté chaudière** : circuit **TDA5200** ; il produit un signal démodulé **TTL 5 V** sur le **fil jaune** du connecteur Micro-Fit 4.
- **Connecteur Micro-Fit 4** côté chaudière : broche 1 = noir/GND, broche 2 = jaune/données, broche 3 = rouge/5 V (optionnel, insuffisant pour alimenter un ESP32/ESP8266), broche 4 non utilisée.
- **Polarité** : la sortie du récepteur est exploitée inversée dans les décodeurs Arduino (`!bit_state`). En émission directe vers la chaudière, le signal doit commencer à l'état **HIGH** et se terminer par une transition (certaines implémentations ajoutent une impulsion finale).

### 4.2 Codage

- **Manchester différentiel** :
  - à chaque période de bit, l'état change systématiquement (horloge) ;
  - si un **front supplémentaire** apparaît au milieu du bit → bit `1` ;
  - pas de front au milieu → bit `0`.
  - Décodage par paires : `00` ou `11` → `0` ; `01` ou `10` → `1`.
- **Demi-période / impulsion courte** : **825 µs**.
- **Période d'un bit** : **1 650 µs** → débit **606,06 bit/s** (≈ 606 bauds).
- **Ordre des bits** : **LSB first** dans chaque octet.
- **Bit-stuffing** : après **cinq `1` consécutifs**, insertion d'un `0`. S'applique aux **octets 4 à 14** (données + checksum), pas au préambule `00 00`, ni à `0x7E` (octet 3), ni à `0xFF` (octet 15), ni à l'épilogue.
- **Structure d'un burst** : **3 trames** identiques à quelques octets près, séparées par ~**33 ms** de pause. Durée d'une trame : ~**215 ms** (128 bits + bits de stuffing).

> Remarque : le blog d'Antoine Grall indiquait que le bit-stuffing ne s'appliquait « qu'aux octets 10 à 14 ». Les implémentations corrigées (etimou, ESPHome, celariss, rtl_433) appliquent le bit-stuffing sur les octets **4 à 14**.

---

## 5. Structure d'une trame

Chaque trame fait **16 octets** sur l'air, transmis LSB first. Elle est très proche de la trame Vaillant VRT340f de Kainhofer.

```text
00 00 7E | ID1 ID2 | 00 20 00 | seq | mode | consigne | 00 | CS1 CS2 | FF | epilogue
 1  2  3 |  4   5  |  6  7  8 |  9  |  10  |    11    | 12 |  13  14 | 15 |    16
```

| Octet | Valeur / exemple | Rôle | Statut |
|---|---|---|---|
| 1–2 | `00 00` | Préambule (sync horloge, pas de données) | Confirmé |
| 3 | `7E` | Début de trame | Confirmé |
| 4–5 | ex. `03 B9` | **ID chaudière** (2 octets) | Confirmé |
| 6 | `00` | Constante | Confirmé empiriquement |
| 7 | `20` | Constante (bit 6 toujours à 1) | Confirmé empiriquement, sens inconnu |
| 8 | `00` | Constante | Confirmé empiriquement |
| 9 | `00`, `01`, `02` | **Numéro de trame** dans le burst de 3 | Confirmé |
| 10 | `80/83/84` (trames 0,1) puis `00/03/04` (trame 2) | **Mode** : `0x80 \| mode` pour les trames 0 et 1, `mode` seul pour la trame 2 ; `mode` = `0` éco/réduit, `3` confort, `4` hors gel | Confirmé par le code et les captures ; sémantique exacte du bit `0x80` non documentée |
| 11 | `00` à `64` (0–100) | **Consigne de chauffe** en % (0 = arrêt) | Confirmé |
| 12 | `00` | Présumé état batterie (0 = OK) — jamais vu à 1 en ERS dans les captures consultées | Hérité de Vaillant, non confirmé côté Frisquet |
| 13–14 | ex. `FE 3D` | **Checksum** 16 bits, poids fort puis poids faible | Confirmé |
| 15 | `FF` | Fin de données / synchronisation | Confirmé |
| 16 | `00` ou `80` | Épilogue / padding d'horloge | Variable selon implémentation/capture ; sans impact apparent sur la réception |

### 5.1 Checksum

```text
CS = (- (octet4 + octet5 + ... + octet12)) & 0xFFFF
octet13 = (CS >> 8) & 0xFF
octet14 = CS & 0xFF
```

Équivalent : la somme des octets 4 à 12 et du checksum 16 bits (octets 13–14) est nulle modulo 65536.

### 5.2 Exemples vérifiés

Trames réelles issues du forum HACF (`00 00` préambule inclus) :

| Trame hexadécimale | ID | Trame | Mode | Consigne | Checksum |
|---|---|---|---|---|---|
| `00 00 7E 03 B9 00 20 00 00 83 64 00 FE 3D FF 80` | `03B9` | 0 | confort (`0x83`) | 100 % | `FE3D` ✓ |
| `00 00 7E 03 B9 00 20 00 01 83 64 00 FE 3C FF 80` | `03B9` | 1 | confort (`0x83`) | 100 % | `FE3C` ✓ |
| `00 00 7E 6E 3F 00 20 00 00 80 00 00 FE B3 FF 80` | `6E3F` | 0 | éco (`0x80`) | 0 % | `FEB3` ✓ |
| `00 00 7E 6E 3F 00 20 00 02 00 00 00 FF 31 FF 80` | `6E3F` | 2 | éco (`0x00`) | 0 % | `FF31` ✓ |
| `00 00 7E 4F AF 00 20 00 00 80 00 00 FE 62 FF 80` | `4FAF` | 0 | éco (`0x80`) | 0 % | `FE62` ✓ |
| `00 00 7E 4F AF 00 20 00 02 00 00 00 FE E0 FF 80` | `4FAF` | 2 | éco (`0x00`) | 0 % | `FEE0` ✓ |
| `00 00 7E 98 0C 00 20 00 00 83 64 00 FE 55 FF 80` | `980C` | 0 | confort (`0x83`) | 100 % | `FE55` ✓ |

### 5.3 Trames spéciales (appairage / test)

Le code ESPHome de `philippemezzadri` met en évidence deux trames longues de **21 octets**, héritées du mode « détection RF » de Kainhofer :

- **Mode test** (« chenille » sur l'afficheur de la chaudière) : en-tête `00 00 7E ...`, compteur en octet 10, registre `0xE0..0xE2` en octet 9, checksum sur 2 octets en positions 18–19.
- **Mode configuration / appairage** : permet d'associer un ID arbitraire à la chaudière (procédure : maintenir le bouton « main » du panneau chaudière 5 s, puis 2 s pour confirmer). C'est une fonctionnalité récente (ESPHome 1.5.5, nov. 2024) qui résout le cas « pas de thermostat d'origine / ID inconnu ».

Ces trames ne font pas partie de l'émission courante de consigne ; elles sont à connaître pour ne pas les confondre avec des trames normales lors d'une capture.

---

## 6. Sémantique et calibration

### 6.1 Modes

| Valeur | Mode | Remarque |
|---|---|---|
| `0` | Réduit / Éco | Libellé variable selon les sources (« réduit », « eco », « lune ») |
| `3` | Confort | |
| `4` | Hors gel | |

Le bit `0x80` du champ mode est positionné sur les trames 0 et 1 du burst, et absent sur la trame 2. Le code ESPHome et etimou l'interprètent ainsi ; l'effet réel du mode sur la chaudière est jugé **faible ou non démontré** par plusieurs utilisateurs (`corti23`, forum HACF). À vérifier sur l'Hydromotrix.

### 6.2 Consigne de chauffe (octet 11)

- Valeur entière **0 à 100**.
- `0` = chaudière arrêtée.
- Les retours terrain indiquent qu'en dessous d'environ **10 %**, la chaudière ne chauffe pas (circulateur seul ou arrêt) ; 20–100 % correspondent à une régulation de température d'eau.
- Lien avec la température de départ d'eau, pour **Hydromotrix / Hydroconfort** (valeurs par défaut d'ESPHome) :

```text
temp_eau (°C) = (consigne + 41) / 1,9
consigne (%)  = temp_eau × 1,9 − 41
```

Exemples : consigne 100 → ~74,2 °C ; consigne 50 → ~47,9 °C ; consigne 10 → ~26,8 °C. Cette relation est une **calibration empirique propre au modèle** ; elle doit être vérifiée sur la chaudière cible (l'ESPHome le précise explicitement).

### 6.3 Cadence d'émission

- Le thermostat d'origine envoie une série de **3 trames** à chaque changement de consigne (confirmé par plusieurs captures).
- Les implémentations de pilotage reproduisent : envoi immédiat sur changement, puis **répétition après 20 s**, puis **rappel toutes les 4 minutes**.
- Si aucune consigne n'est reçue pendant **15 minutes**, l'ESPHome arrête d'émettre (la chaudière passe alors en sécurité). La cadence exacte du satellite d'origine sur une longue période n'est pas documentée formellement.

---

## 7. Corrections et divergences entre les sources

Points importants à garder en tête pour ne pas bâtir sur des données erronées :

1. **Décalage d'un bit dans l'article d'Antoine Grall.**  
   Les octets publiés (`... BF E6 F3 ... FD 44 ...`) sont la même trame décalée d'un bit (un `0` de départ a été perdu dans le découpage). En réajustant, on obtient :
   `00 00 7E CD F7 00 20 00 00 83 55 00 FD 44 FF 00`  
   avec checksum `FD44 = -(CD+F7+00+20+00+00+83+55+00)` ✓. Et donc un ID `CDF7`, une consigne de `0x55 = 85 %`, en mode confort. C'est la correction publiée par etimou après ré-enregistrement SDR.
2. **Plage du bit-stuffing** : octets **4 à 14**, et non « 10 à 14 ».
3. **Octet 10** : ce n'est pas un indicateur de préchauffage d'eau (interprétation issue de Vaillant), mais le **mode de fonctionnement** (`0/3/4`) avec un bit `0x80` sur les deux premières trames.
4. **Octet 13–14** : checksum sur **16 bits** (et non un simple octet 14) ; l'octet 13 vaut `0xFD` ou `0xFE` selon le cas.
5. **ID dans le sketch transceiver de ChristopheHD** : le sketch imprime `7E-xx-xx` comme ID (ex. `7E-98-C`) car il n'enlève pas le préambule ; le vrai ID est `98 0C` (octets 4–5 de la trame complète). Utiliser le décodeur etimou ou corriger l'extraction.
6. **Plusieurs IDs captés** : il est courant de capter les trames d'un voisin équipé Frisquet. Vérifier l'ID en changeant soi-même la consigne, ou le lire sur la carte du récepteur (souvent imprimé en bas à gauche).
7. **Octet final** : les captures/etimou montrent `FF 80`, les composants ESPHome émettent `FF 00`. Les deux fonctionnent ; l'octet 16 est vraisemblablement un padding d'horloge. À confirmer sur une capture du satellite d'origine.
8. **rtl_433** : le décodeur `vaillant_vrt340f` accepte la même structure de trame, mais :
   - il doit être utilisé à **433,42 MHz** (et non à la fréquence Vaillant 868,275 MHz) ;
   - il expose `heating_temp` = consigne et `id` correctement ;
   - il interprète mal l'octet 10 (champ `water` toujours « ON ») et **n'expose ni le mode (0/3/4) ni le numéro de trame (0–2)**. Un décodeur Frisquet dédié (ou un fork) est préférable pour un monitoring complet.

---

## 8. Options techniques pour monitorer l'Hydromotrix

| Approche | Principe | Avantages | Inconvénients / risques | Recommandation |
|---|---|---|---|---|
| **A. Écoute RF passive (RTL-SDR)** | RTL-SDR accordé à **433,42 MHz**, démodulation AM/OOK, décodage Manchester différentiel (rtl_433 ou décodeur maison) | 100 % non invasive, ne touche pas à la chaudière, permet de voir aussi la cadence et les trames réelles du satellite ; SDR peu coûteux | Nécessite une bonne réception (antenne, proximité) ; décodeur `vaillant_vrt340f` à adapter (mode + n° de trame) ; risque de capter les voisins | **Idéale pour la phase d'observation** et pour comprendre le comportement réel du satellite |
| **B. Écoute filaire du signal démodulé** | Brancher un ESP32/Arduino (entrée haute impédance + GND commun) sur le **fil jaune** du récepteur TDA5200 ; décoder les trames par interruption | Très fiable, insensible aux parasites RF, code de décodage déjà éprouvé (etimou, ChristopheHD) ; permet aussi de sniffer sans émission | Nécessite d'ouvrir le récepteur/la chaudière ; ne pas alimenter l'ESP depuis le 5 V de la chaudière ; veiller à la masse commune | **Idéale pour un monitoring permanent** une fois la preuve de concept faite |
| **C. RFLink / transceiver 433,42 MHz** | Module RF 433,42 MHz piloté par Arduino (firmware Frisquet dédié) ou kit Nodo-Shop | Permet écoute et émission sans fil, solution documentée | Matériel 433,42 spécifique (un 433,92 ne convient pas) ; firmware dédié ; plus coûteux | Utile surtout si l'on veut ensuite **piloter** la chaudière sans fil |
| **D. Remplacement du récepteur (ESPHome)** | ESP32 relié directement à la prise Micro-Fit 4, émule le satellite | Solution de pilotage complète, maintenue, avec appairage et mode test | Ce n'est plus du monitoring : on remplace le satellite ; nécessite ID ou appairage ; alimentation externe | Pour l'objectif « piloter », pas pour « observer » |

### Scénario conseillé (à valider à l'étape suivante)

1. **Observer d'abord en RF** avec un RTL-SDR à 433,42 MHz (ou, si l'accès à la chaudière est facile, directement sur le fil jaune) ;
2. Capturer plusieurs changements de consigne et identifier :
   - l'ID de la chaudière (et distinguer d'éventuels voisins) ;
   - le format exact des 3 trames, l'épilogue réel, la cadence et les bits de mode ;
   - la correspondance consigne (%) ↔ température d'eau sur l'Hydromotrix.
3. Choisir ensuite la solution de monitoring permanent (SDR + décodeur logiciel, ou ESP32 sur fil jaune avec publication MQTT/Home Assistant).

---

## 9. Points ouverts / à vérifier empiriquement

- Fréquence exacte du satellite de l'installation : **433,42 MHz** attendu, à confirmer par balayage SDR (tolérance du quartz).
- Signification exacte du bit `0x80` de l'octet 10 (trames 0–1 vs trame 2) et rôle réel du mode sur la chaudière.
- Octet 12 : état batterie présumé (jamais observé à 1 dans les captures ERS consultées).
- Octets 6–8 (`00 20 00`) : constants, signification inconnue.
- Épilogue : `00` ou `80` selon les sources ; impact réel sur la réception.
- Cadence réelle du satellite d'origine hors changement de consigne (la répétition 20 s / 4 min et le timeout 15 min sont des choix d'implémentation).
- Variantes matérielles : quelques rapports HACF (2025) mentionnent un satellite Prestige plus récent avec un connecteur différent et des timings différents. L'Hydromotrix ERS est en revanche explicitement citée comme testée avec succès par etimou, ChristopheHD et ESPHome.

---

## 10. Références

- Kainhofer, *Decoding the wireless heating control Vaillant CalorMatic 340f (868MHz)* :  
  <http://wiki.kainhofer.com/hardware/vaillantvrt340f>  
  <http://wiki.kainhofer.com/hardware/vaillantvrt340f_protocol>
- Antoine Grall, *Décodage du signal Frisquet Eco Radio System* :  
  <https://antoinegrall.wordpress.com/decodage-frisquet-ers/>
- etimou, *frisquet-arduino* :  
  <https://github.com/etimou/frisquet-arduino>
- philippemezzadri, *frisquet-esphome* :  
  <https://github.com/philippemezzadri/frisquet-esphome>
- celariss, *frisquet_boiler_thermostat* :  
  <https://github.com/celariss/frisquet_boiler_thermostat>
- ChristopheHD, *frisquet-arduino* (RFLink / transceiver 433,42 MHz) :  
  <https://github.com/ChristopheHD/frisquet-arduino>
- rtl_433, décodeur Vaillant VRT340f :  
  <https://github.com/merbanan/rtl_433/blob/master/src/devices/vaillant_vrt340f.c>
- Forum HACF, *Pilotage Chaudière Frisquet ECO Radio System via ESPHome* :  
  <https://forum.hacf.fr/t/pilotage-chaudiere-frisquet-eco-radio-system-via-esphome/10151>
- Forum Domoticz, *[Tuto] Régulation d'une chaudière Frisquet ECO radio System* :  
  <https://easydomoticz.com/forum/viewtopic.php?t=1486>
- OpenFrisio (Visio 868 MHz — hors périmètre ERS) :  
  <https://github.com/FreedomNX/OpenFrisio>
