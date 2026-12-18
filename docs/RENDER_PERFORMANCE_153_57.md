# KKO · Rendu et ergonomie des cartes · 153.57

## Plan et critères de validation

| Ordre | Travail | Contrôle |
|---|---|---|
| 1 | Réutiliser les positions du plateau et espacer les mesures de la main et des colonnes | Un score ou un passage de priorité conserve les positions. Un empilement ou un changement de fenêtre les recalcule. |
| 2 | Conserver les cartes de la main individuellement | Lors d’un changement de priorité, les cartes restent attachées et leurs motifs d’indisponibilité évoluent. Après retrait ou tri, le geste utilise le bon indice. |
| 3 | Limiter les copies du récepteur WebSocket | Les opérations d’une révision sont atomiques. Une mutation locale ne change jamais la révision de référence. Une rupture de séquence demande un nouvel état. |
| 4 | Réutiliser les lignes de la Pile assistée par identifiant d’action | Une nouvelle action laisse les autres lignes en place. La résolution, le ciblage et les permissions suivent le dernier état. |
| 5 | Contrôler les cartes et leurs commandes sur plusieurs formats | Le joueur peut lire les compteurs, atteindre les cartes et ouvrir la Pile sans qu’elle soit masquée par la main. |
| 6 | Comparer avec le commit `e6bde0e` | Mesurer sur les mêmes scénarios et conserver les résultats défavorables autant que les gains. |

## Détails de mise en œuvre

- Le plateau conserve une seule disposition. La clé décrit les groupes ordonnés, les proportions des cartes, les rattachements, les capacités, les pièges, la zone de blocage, le choix de destination et les dimensions utiles. Les références aux joueurs et aux objets proviennent toujours du nouvel état. Un observateur suit les dimensions de la colonne de droite.
- Les cartes de la main utilisent l’identité du joueur, la zone, la version d’entrée lorsqu’elle existe et le contenu de la face. Les exemplaires indiscernables sont associés dans leur ordre d’apparition. Les cartes suspendues et celles utilisées pour les paiements disposent de clés distinctes.
- Le récepteur duplique uniquement les ancêtres modifiés pour préparer la révision. Il conserve une copie profonde à la sortie, l’interface pouvant modifier son état. Les messages réseau, le filtrage par rôle et le moteur serveur restent identiques.
- Les lignes de la Pile conservent leurs contrôles tant qu’ils restent valides. Une modification des cibles ou du contenu peut remplacer l’intérieur de la ligne. Les repères de priorité et les boutons de paiement sont actualisés séparément.

## Contrôle visuel et interactions

Les vues ont été examinées en 1440 × 1000, 1024 × 768, 844 × 390 et 640 × 360. En 390 × 844, KKO affiche sa demande de passage en paysage. Le scénario chargé utilise 12 cartes sur le terrain, 10 en main et 5 actions dans la Pile. Les illustrations du catalogue dépendent du réseau. Les dos de carte provisoires ont aussi été observés.

| Constat | Correction et contrôle |
|---|---|
| Bas de la Pile agrandie masqué par la main | Le plateau passe au-dessus de la main pendant l’ouverture. Test de la cible réelle au bas de la fenêtre. |
| Compteur de deck tronqué au format étroit | Colonnes et espacements ajustés. Vérification des limites du compteur après redimensionnement. |
| Rendu de la Pile hétérogène | Libellés sur plusieurs lignes, paiement aux couleurs de la table, indicateurs d’ouverture, de fermeture et de réponse, focus visible. |
| Cartes compactes coupées dans la Pile manuelle sous WebKit | Sur une surface haute de 65,5 px, les deux découpes laissaient 37,7 px de vide. Le calcul utilise désormais la hauteur imprimée avant zoom. Les tests contrôlent les deux découpes, leur jointure et les proportions de l’image. |
| Zoom de la main parfois décalé | La prévisualisation attend la fin de la transition réelle avant d’être ajustée. Le double visuel reste hors de l’ordre de tabulation et des sélecteurs de cartes jouables. |
| Sélection tactile manquée après un changement de choix | Le geste court terminé sélectionne la carte, même sans clic synthétique. Le clic éventuel du même geste ne sélectionne pas une seconde fois. |

## Reproduire les mesures

Avec Node.js, Playwright et Chrome, depuis le dépôt, préparer une copie de référence dans un nouveau dossier voisin.

```powershell
$ref = New-Item -ItemType Directory -Path ../kko-ref-153-56
git archive e6bde0e public | tar -xf - -C $ref.FullName
node tests/test_incremental_render.cjs
node tests/test_incremental_render.cjs --bench ../kko-ref-153-56/public
node tests/test_state_transport.cjs
node tests/bench_state_receiver.cjs ../kko-ref-153-56/public
```

## Résultats avant et après

Chrome 159.0.8154.108 en mode headless, sur le même ordinateur. Les tests comparent la 153.56 et la 153.57 dans l’ordre A, B, B, A avec six échauffements puis vingt mesures par passage, soit 40 observations par version, format et scénario. Les deux versions utilisent le même catalogue et des illustrations locales de substitution. Les mouvements sont réduits. Le format 844 × 390 utilise l’émulation mobile de Chrome.

Le chronomètre couvre `handleServerMessage` pour un état complet en mémoire, suivi d’une lecture qui force la mise en page. Le réseau, la peinture, le serveur, la réception des correctifs incrémentaux et les rappels différés sont exclus. Les chiffres mesurent le travail synchrone de l’interface et ne donnent pas une fréquence d’affichage.

Les quatre premiers scénarios de chaque format suivent 20 cartes sur le terrain, 7 en main, 8 piles de zones et 1 jeton. Les lignes « Pile » simulent un changement de score adverse en mode assisté avec une Pile inchangée de profondeur N et comptent uniquement les lignes d’action détachées. Le compteur « 0 » ne signifie donc pas que toute l’interface est immobile.

| Fenêtre | Scénario | Médiane (ms) | Baisse de la médiane | P95 (ms) | Éléments remplacés |
|---|---|---:|---:|---:|---:|
| 1440 × 1000 | Pioche adverse | 15,2 → 12,6 | 17,1 % | 17,0 → 17,9 | 1 → 1 |
| 1440 × 1000 | Score adverse | 12,8 → 9,4 | 26,6 % | 16,4 → 13,7 | 1 → 1 |
| 1440 × 1000 | Marqueur de puissance | 19,0 → 14,7 | 22,6 % | 31,0 → 18,2 | 1 → 1 |
| 1440 × 1000 | Priorité | 15,3 → 9,0 | 41,2 % | 17,6 → 10,1 | 7 → 0 |
| 1440 × 1000 | Pile · 0 | 14,2 → 9,2 | 35,2 % | 16,7 → 10,9 | 0 → 0 |
| 1440 × 1000 | Pile · 1 | 14,2 → 9,0 | 36,6 % | 16,5 → 11,3 | 1 → 0 |
| 1440 × 1000 | Pile · 3 | 15,3 → 10,2 | 33,3 % | 18,4 → 11,8 | 3 → 0 |
| 1440 × 1000 | Pile · 5 | 15,8 → 9,4 | 40,5 % | 22,2 → 10,3 | 5 → 0 |
| 1440 × 1000 | Pile · 10 | 16,4 → 9,9 | 39,6 % | 20,2 → 11,7 | 10 → 0 |
| 1440 × 1000 | Pile · 20 | 17,1 → 10,8 | 36,8 % | 22,7 → 14,1 | 20 → 0 |
| 844 × 390 | Pioche adverse | 22,4 → 10,6 | 52,7 % | 28,0 → 13,4 | 1 → 1 |
| 844 × 390 | Score adverse | 21,9 → 8,4 | 61,6 % | 25,1 → 10,6 | 1 → 1 |
| 844 × 390 | Marqueur de puissance | 25,9 → 14,9 | 42,5 % | 30,1 → 16,8 | 1 → 1 |
| 844 × 390 | Priorité | 21,6 → 8,6 | 60,2 % | 27,7 → 9,8 | 7 → 0 |
| 844 × 390 | Pile · 0 | 21,1 → 9,3 | 55,9 % | 27,2 → 11,3 | 0 → 0 |
| 844 × 390 | Pile · 1 | 18,5 → 8,2 | 55,7 % | 22,0 → 9,2 | 1 → 0 |
| 844 × 390 | Pile · 3 | 18,6 → 9,1 | 51,1 % | 24,8 → 11,6 | 3 → 0 |
| 844 × 390 | Pile · 5 | 19,5 → 9,0 | 53,8 % | 22,3 → 9,9 | 5 → 0 |
| 844 × 390 | Pile · 10 | 21,6 → 9,5 | 56,0 % | 27,9 → 11,8 | 10 → 0 |
| 844 × 390 | Pile · 20 | 21,8 → 9,6 | 56,0 % | 31,7 → 11,0 | 20 → 0 |

Les médianes baissent dans les vingt cas. Le P95, seuil qui couvre 95 % des durées observées, augmente sur la pioche adverse à 1440 × 1000, de 17,0 à 17,9 ms. Cet échantillon ne permet pas de trancher entre variation de mesure et ralentissement reproductible.

### Récepteur WebSocket

Un test séparé sous Node.js 24.19.0 injecte un changement de score dans un état avec vingt cartes et cent entrées de journal. Chaque passage mesure mille correctifs après cent échauffements, soit deux mille correctifs par version en ordre A, B, B, A. La médiane passe de 0,1657 à 0,0860 ms (−48,1 %), le P95 de 0,2028 à 0,1218 ms. Le temps économisé est inférieur à un dixième de milliseconde par message sur cet exemple. Cette mesure exclut le réseau et le rendu.

### Couverture de non-régression

| Suite | Résultat et périmètre |
|---|---|
| `test_incremental_render.cjs` | 94 vérifications sur deux formats, dont identité, permissions, focus, réordonnancement, redimensionnement et Pile agrandie |
| `test_state_transport.cjs` et `test_state_transport*.py` | Cas JavaScript de mutation et de reprise, 21 tests Python dont 6 d’intégration WebSocket |
| `test_manual_motion.cjs` | 78 scénarios entre deux clients sur serveur local |
| `test_mobile_manual_ui.cjs` | 168 vérifications sur trois formats, trois langues et deux places |
| `test_stack_browser_compat.cjs` | 16 cas Chromium et WebKit, Pile assistée et manuelle, chargement local et différé |
| `test_stack_interaction_ui.cjs` | 100 cas d’interaction avec la Pile |
| `test_semantic_ui.cjs` | 74 contrôles par format, dont le retrait des droits de paiement |
| `test_hand_interactions.cjs` | Sélection avec et sans clic synthétique, annulation et coûts de cartes |
| `test_totals_overlap.cjs` | Sept dimensions de fenêtre, de 740 × 360 à 1920 × 1200 |

Le test solo compare les dimensions de chaque main après les transitions, puis vérifie séparément le facteur d’agrandissement de 1,12 de la main active. La même vérification passe sur les deux versions. Les contrôles de continuité des choix, des raccourcis clavier, de Grimoire et de la prévisualisation des raretés passent également.

Dans la colonne étroite, une Pile longue peut nécessiter un défilement pour accéder à un paiement. Un nom de joueur peut aussi passer à la ligne. L’ouverture de la Pile permet de consulter les détails en grand.

Ces essais ne constituent pas une certification sur appareil physique ou sur Safari macOS/iOS.
