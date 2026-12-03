-- Relevés de la collecte de tendances (tools/collecte), envoyés par
-- POST /api/collecte. IF NOT EXISTS : l'API rejoue ce fichier au démarrage.
CREATE TABLE IF NOT EXISTS collecte_termes (
  terme TEXT PRIMARY KEY,
  -- Identifiant de tendance de signals.json, ou NULL si le terme n'y est rattaché
  trend_id TEXT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS collecte_releves (
  terme TEXT NOT NULL,
  plateforme TEXT NOT NULL CHECK (
    plateforme IN (
      'tiktok',
      'youtube',
      'google_trends',
      'pinterest',
      'reddit',
      'creative_center'
    )
  ),
  collected_at TIMESTAMPTZ NOT NULL,
  -- { indicateurs: [{ libelle, valeur, unite? }], liens: [...], associes: [...] }
  contenu JSONB NOT NULL,
  received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (terme, plateforme, collected_at)
);
