# Envoi et suivi des emails

Le 9 décembre 2026, Yann a confirmé que les destinataires de ses emails avaient
déjà donné leur accord au suivi par pixel. Il demande que ce consentement ne lui
soit plus redemandé à chaque envoi. La configuration de son instance conserve
cette déclaration avec `BREVO_PIXEL_TRACKING_CONSENT_CONFIRMED=true`.

Ne pas réintroduire de liste de destinataires autorisés, de référence obligatoire
ou de test préalable du suivi comme condition d'envoi. Le suivi est géré par Brevo;
sa vérification et les événements observés sont des informations, pas un verrou.
Ne jamais annoncer une livraison, une ouverture ou un clic sans événement réel.

Conserver l'authentification privée, l'approbation du brouillon exact avant envoi,
la validation de l'expéditeur et la protection contre les doublons. Cette demande
ne constitue pas un ordre d'envoyer un email particulier ou une campagne.
