# Rendu de la table KKO · bêta 153.56

## Résultats

La référence est la copie locale de la bêta 153.55 du 18 décembre 2026. Elle inclut le correctif qui maintient la carte sous le pointeur pendant les actions adverses. Les mesures précèdent l’intégration des changements de la bêta 153.55 publiée le 8 décembre, notamment les boutons de quantité de Scry et Show.

| Fenêtre | Changement | Médiane avant → après (ms) | Baisse | P95 avant → après (ms) | Éléments remplacés avant → après |
|---|---|---:|---:|---:|---:|
| 1440 × 1000 | Pioche adverse | 104,4 → 15,0 | 85,6 % | 130,1 → 18,0 | 36 → 1 |
| 1440 × 1000 | Score adverse | 83,8 → 12,9 | 84,6 % | 105,0 → 16,6 | 36 → 1 |
| 1440 × 1000 | Marqueur de puissance | 93,8 → 18,2 | 80,6 % | 116,3 → 21,2 | 36 → 1 |
| 1440 × 1000 | Priorité | 104,1 → 14,5 | 86,1 % | 125,0 → 17,6 | 36 → 7 |
| 844 × 390 | Pioche adverse | 111,9 → 22,0 | 80,3 % | 141,6 → 26,8 | 36 → 1 |
| 844 × 390 | Score adverse | 91,6 → 22,5 | 75,4 % | 117,8 → 29,7 | 36 → 1 |
| 844 × 390 | Marqueur de puissance | 98,7 → 23,6 | 76,1 % | 114,2 → 36,7 | 36 → 1 |
| 844 × 390 | Priorité | 108,9 → 18,5 | 83,0 % | 133,5 → 23,6 | 36 → 7 |

Le P95 est la durée sous laquelle se terminent 95 % des mises à jour mesurées. La dernière colonne compte les anciens éléments qui ne sont plus attachés à la page après une mise à jour. Elle suit 20 cartes sur le terrain, 7 cartes en main, 8 piles et 1 jeton. Elle exclut les éléments d’interface comme les textes et l’éventail adverse.

Lors d’une pioche adverse, seule la pile du deck change parmi les 36 éléments suivis. La main de l’adversaire et ses compteurs sont mis à jour séparément. Un changement de score remplace le Réceptacle concerné. Un changement de puissance remplace la carte concernée. Dans le scénario de priorité, la main est recalculée et ses sept cartes changent de présentation.

## Méthode

- Chrome 159.0.8154.108 en mode headless, sur le même ordinateur. La fenêtre de 844 × 390 utilise l’émulation mobile de Chrome.
- Les deux versions utilisent le même catalogue et les mêmes illustrations locales de substitution. Les mouvements sont réduits pour limiter la variabilité. Les tests de déplacement et de glisser-déposer couvrent séparément les animations.
- Le test construit un état complet en mémoire, puis mesure l’appel à `handleServerMessage` et force le calcul de la mise en page avant d’arrêter le chronomètre. La génération du message, le réseau, le traitement serveur, la peinture et les rappels différés à l’image suivante sont exclus. Ces durées ne permettent pas de déduire une fréquence d’affichage ou une autonomie.
- Chaque scénario commence par six mises à jour de chauffe. Deux passages de vingt mesures par version et par format donnent 40 mesures par ligne et par version. Ordre des passages pour chaque format A, B, B, A avec A = 153.55 et B = 153.56.
- La pioche alterne deux tailles de main adverse avec la variation inverse du deck. Le score augmente à chaque tour de mesure. Le marqueur de puissance alterne entre +1 et +2. La priorité alterne entre les deux joueurs en mode assisté. Ces états contrôlés isolent le coût de chaque modification.

## Reproduire les mesures

Depuis le dossier KKO, avec Node.js, Playwright et Chrome disponibles, exécuter les commandes suivantes.

```powershell
node tests/test_incremental_render.cjs
node tests/test_incremental_render.cjs --bench _A_NE_PAS_UPLOADER/tests/bench-153-55/public
```

Le second argument désigne la copie de référence des fichiers HTML, CSS et JavaScript. Cette copie est conservée localement hors publication. Sur une autre machine, fournir le chemin du répertoire `public` de la version de référence. Sans chemin, `--bench` mesure uniquement la version courante. `KKO_ROUNDS` permet d’ajuster le nombre de mesures par passage.

## Vérifications de non-régression

| Suite | Résultat | Couverture |
|---|---:|---|
| `test_incremental_render.cjs` | 58/58 | 29 vérifications par format, dont la conservation du focus, l’ordre des cartes, la confidentialité, les effets liés, la pile manuelle et les droits du spectateur |
| `test_manual_motion.cjs` | 78/78 | Deux clients reliés au serveur local, dans les deux sens de jeu, sur ordinateur, mobile émulé et combinaison des deux |
| `test_mobile_manual_ui.cjs` | 168/168 | Trois formats, trois langues et deux places de joueur, avec dépôt, empilement tactile, recherche et annulation |

Le test `test_drag_cleanup.cjs` couvre également le geste avant et après le seuil de déplacement, la reprise de la capture après remplacement d’une carte, le retrait réel de la source et les interruptions du navigateur. Les tests de main solo attendent désormais la fin des transitions avant de mesurer les cartes. Le test des marqueurs fixe la langue des titres qu’il compare.

## Maintenance

- Les calculs de règles, de position et de visibilité sont réévalués sur chaque état. Le client compare le contenu produit et le contexte des commandes pour décider quels éléments conserver. Une carte dont la présentation change peut encore être remplacée. Le transfert de capture du pointeur reste utile dans ce cas.
- Les cartes et les jetons du plateau sont identifiés par instance, les piles par propriétaire et par zone. La main est réutilisée comme un ensemble lorsque son contenu, les actions disponibles et ses indices restent identiques. Les dialogues temporaires et les effets visuels peuvent évoluer indépendamment.
- Quand un nouveau gestionnaire d’événement capture une valeur qui change le comportement sans modifier le HTML, inclure cette valeur dans le contexte de rendu ou la relire au moment du geste. Lier les gestionnaires uniquement aux nouveaux éléments.
- Les libellés sont mesurés par groupes successifs, d’abord en entier, puis en version courte si nécessaire, avant de passer aux icônes. Les dimensions des totaux sont revérifiées quand leur contenu ou la géométrie change.
