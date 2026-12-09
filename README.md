# NovaiaWeb · MCP Brevo unifié

Ce projet prolonge `novaiax/MCP-Brevo` (base `ef8fb28`). Les outils Python historiques restent disponibles. Le catalogue complémentaire est inspiré de `samihalawa/brevo-mcp` (référence `38ffeed`) et réimplémenté en Python : aucune dépendance au serveur tiers, à Smithery ou à son code d’exécution.

## Fonctions

- Email : préparer un message individuel, vérifier l’expéditeur actif, soumettre le brouillon approuvé une seule fois, puis lire les événements du message exact par identifiant Brevo. L’acceptation, la livraison et l’ouverture sont des résultats distincts.
- Sont aussi exposés : compte, domaines, expéditeurs, contacts, listes, imports, modèles, campagnes en préparation, CRM, SMS, WhatsApp, Conversations, webhooks, e-commerce, inbound et sous-comptes. `brevo_capabilities` liste les opérations exactes. Ce catalogue n’est pas toute l’API Brevo. Certaines opérations nécessitent un produit ou une permission du compte.
- Les nouveaux outils d’écriture séparent aperçu et exécution. Le jeton d’aperçu protège l’intégrité du contenu, **ne remplace pas un accord humain**, et expire en 15 minutes. Un registre SQLite persistant empêche de répéter la même tentative, même avec un nouvel aperçu. Toute tentative d’issue incertaine doit être réconciliée dans le journal avant une nouvelle action.
- Les écritures héritées et les écritures hors de l’envoi individuel suivi sont désactivées par défaut. Ne pas les activer pour contourner l’approbation ou envoyer des campagnes.
- Le serveur ne fabrique pas un événement « ouvert ». Il bloque l’envoi suivi tant que l’observation sur une boîte de test contrôlée n’a pas confirmé le suivi et que l’adresse n’est pas autorisée côté serveur. Un événement d’ouverture ne prouve pas une lecture humaine.
- L’API utilisée ici ne garantit pas de remettre le message dans un fil existant. `same_thread_required=true` bloque la préparation plutôt que de présenter un nouvel envoi comme une réponse.

## Vérification locale (aucun contact Brevo)

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

Le test HTTP vérifie l’authentification, la découverte et un appel MCP. Les appels au fournisseur sont simulés. Aucun accès de production n’est nécessaire.

## Démarrage privé

Le code reste compatible avec Railway. Conserver le projet Railway existant seulement si c’est bien le service propriétaire voulu. Configurer les variables protégées de l’hébergeur et un volume persistant pour SQLite. Les noms figurent dans `.env.example`. Ne pas mettre de valeurs dans Git.

1. Déployer cette branche sur un service privé. Définir deux valeurs aléatoires distinctes : `MCP_BREVO_BEARER_TOKEN` et `MCP_BREVO_APPROVAL_SECRET` (32 caractères minimum), et le chemin absolu `MCP_BREVO_STATE` sur volume persistant.
2. En HTTP, connecter l’URL du service suivie de `/mcp`, avec un client capable d’envoyer `Authorization: Bearer …`. Le serveur refuse toute requête non authentifiée. Si le client impose OAuth, utiliser une passerelle OAuth privée compatible ; ne pas retirer l’authentification. Aucun support de ce mode d’authentification dans un client donné n’est supposé.
3. `MCP_BREVO_TRANSPORT=sse` conserve le chemin SSE historique `/sse`, avec le même contrôle d’accès. `stdio` est également utilisable localement dans un client configuré.
4. Appeler `brevo_capabilities`, puis `get_account_info` ou `brevo_read` avec `senders.list`, d’abord en lecture seule. La visibilité des outils dans Dot doit être vérifiée après la connexion.
5. Avant tout envoi suivi, confirmer sur une boîte de test contrôlée que ce canal produit effectivement les événements attendus. Configurer `BREVO_OPEN_TRACKING_VERIFIED` et `BREVO_TRACKED_RECIPIENTS` seulement après vérification. Le code ne change ni les préférences Brevo ni l’état de consentement du destinataire.

## Provenance

- Base propriétaire : [novaiax/MCP-Brevo](https://github.com/novaiax/MCP-Brevo).
- Périmètre complémentaire : [samihalawa/brevo-mcp](https://github.com/samihalawa/brevo-mcp), déclaré MIT, utilisé comme inventaire de fonctions.
- API : [envoi individuel](https://developers.brevo.com/reference/send-transac-email) et [rapport d’événements](https://developers.brevo.com/reference/get-email-event-report).
