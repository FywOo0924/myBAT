PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS matches (
    fight_id INTEGER PRIMARY KEY,
    replay_sha256 TEXT NOT NULL,
    format_version INTEGER NOT NULL,
    client_version TEXT NOT NULL,
    game_version TEXT NOT NULL,
    map_id INTEGER NOT NULL,
    map_name TEXT NOT NULL,
    map_scene TEXT NOT NULL,
    lobby_type TEXT NOT NULL,
    status TEXT NOT NULL,
    duration_s REAL NOT NULL,
    start_time_unix INTEGER,
    end_time_unix INTEGER,
    winner_team INTEGER,
    victory_level INTEGER,
    elo_low REAL,
    elo_high REAL,
    replay_path TEXT NOT NULL,
    battle_start_stream_ms INTEGER,
    clock_source TEXT,
    stream_duration_s REAL,
    clock_duration_delta_s REAL,
    imported_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS match_players (
    fight_id INTEGER NOT NULL,
    player_id INTEGER NOT NULL,
    team_id INTEGER NOT NULL,
    slot_idx INTEGER,
    name TEXT NOT NULL,
    country TEXT NOT NULL,
    country_id INTEGER,
    spec_ids_json TEXT NOT NULL,
    is_bot INTEGER NOT NULL,
    online INTEGER,
    deserter INTEGER NOT NULL,
    elo_before REAL,
    elo_after REAL,
    destruction INTEGER NOT NULL,
    losses INTEGER NOT NULL,
    objectives_captured INTEGER NOT NULL,
    destruction_score INTEGER NOT NULL,
    losses_score INTEGER NOT NULL,
    damage_dealt REAL NOT NULL,
    damage_received REAL NOT NULL,
    supply_used REAL NOT NULL,
    total_spawned_unit_score INTEGER NOT NULL,
    total_refunded_unit_score INTEGER NOT NULL,
    opening_style_tag TEXT,
    PRIMARY KEY (fight_id, player_id),
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS unit_lifecycles (
    fight_id INTEGER NOT NULL,
    net_id INTEGER NOT NULL,
    owner_player_id INTEGER NOT NULL,
    unit_type_id INTEGER NOT NULL,
    info_index INTEGER NOT NULL,
    option_ids_json TEXT NOT NULL,
    category TEXT,
    base_cost INTEGER NOT NULL,
    supply_consumed REAL NOT NULL,
    supply_consumed_cost REAL,
    refund_value REAL,
    damage_dealt REAL NOT NULL,
    friendly_damage_dealt REAL NOT NULL,
    damage_received REAL NOT NULL,
    damage_value_dealt REAL,
    kill_count INTEGER NOT NULL,
    kill_participation REAL,
    estimated_economic_roi REAL,
    spawn_time_unix INTEGER,
    death_time_unix INTEGER,
    spawn_s REAL,
    death_s REAL,
    survival_s REAL,
    was_refunded INTEGER NOT NULL,
    was_airdropped INTEGER NOT NULL,
    self_destruction INTEGER NOT NULL,
    building_destroyed_count INTEGER NOT NULL,
    remove_reason TEXT NOT NULL CHECK (remove_reason IN ('killed', 'refunded', 'survived')),
    is_zero_value_death INTEGER NOT NULL DEFAULT 0,
    combined_arms_flag TEXT,
    PRIMARY KEY (fight_id, net_id),
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS unit_deaths (
    fight_id INTEGER NOT NULL,
    death_idx INTEGER NOT NULL,
    time_unix INTEGER,
    killer_net_id INTEGER NOT NULL,
    victim_net_id INTEGER NOT NULL,
    PRIMARY KEY (fight_id, death_idx),
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS semantic_entities (
    fight_id INTEGER NOT NULL,
    net_id INTEGER NOT NULL,
    entity_kind TEXT NOT NULL,
    owner_player_id INTEGER NOT NULL,
    unit_type_id INTEGER,
    option_ids_json TEXT NOT NULL DEFAULT '[]',
    born_stream_ms INTEGER NOT NULL,
    end_stream_ms INTEGER,
    removal_reason_hex TEXT,
    PRIMARY KEY (fight_id, net_id),
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS semantic_positions (
    fight_id INTEGER NOT NULL,
    net_id INTEGER NOT NULL,
    sample_idx INTEGER NOT NULL,
    stream_time_ms INTEGER NOT NULL,
    battle_s REAL,
    x REAL,
    y REAL,
    z REAL,
    parent_net_id INTEGER,
    PRIMARY KEY (fight_id, net_id, sample_idx),
    FOREIGN KEY (fight_id, net_id) REFERENCES semantic_entities(fight_id, net_id) ON DELETE CASCADE,
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS objective_events (
    fight_id INTEGER NOT NULL,
    event_idx INTEGER NOT NULL,
    stream_time_ms INTEGER NOT NULL,
    battle_s REAL,
    zone_id INTEGER NOT NULL,
    owner_team INTEGER,
    player_id INTEGER NOT NULL,
    taken INTEGER NOT NULL,
    PRIMARY KEY (fight_id, event_idx),
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS shot_events (
    fight_id INTEGER NOT NULL,
    event_idx INTEGER NOT NULL,
    stream_time_ms INTEGER NOT NULL,
    battle_s REAL,
    shooter_net_id INTEGER NOT NULL,
    ammo_id INTEGER NOT NULL,
    target_net_id INTEGER,
    target_x REAL,
    target_y REAL,
    target_z REAL,
    PRIMARY KEY (fight_id, event_idx),
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS damage_events (
    fight_id INTEGER NOT NULL,
    event_idx INTEGER NOT NULL,
    stream_time_ms INTEGER NOT NULL,
    battle_s REAL,
    victim_net_id INTEGER NOT NULL,
    amount REAL NOT NULL,
    previous_health REAL NOT NULL,
    current_health REAL NOT NULL,
    attacker_net_id INTEGER,
    attribution_confidence REAL,
    attribution_method TEXT,
    attributed_shot_idx INTEGER,
    PRIMARY KEY (fight_id, event_idx),
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS status_samples (
    fight_id INTEGER NOT NULL,
    net_id INTEGER NOT NULL,
    status_kind TEXT NOT NULL CHECK (status_kind IN ('health', 'stress', 'supply')),
    sample_idx INTEGER NOT NULL,
    stream_time_ms INTEGER NOT NULL,
    battle_s REAL,
    value REAL NOT NULL,
    PRIMARY KEY (fight_id, net_id, status_kind, sample_idx),
    FOREIGN KEY (fight_id, net_id) REFERENCES semantic_entities(fight_id, net_id) ON DELETE CASCADE,
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS analysis_runs (
    fight_id INTEGER PRIMARY KEY,
    analysis_version INTEGER NOT NULL,
    opening_ghost_count INTEGER NOT NULL,
    opening_linked_count INTEGER NOT NULL,
    engagement_count INTEGER NOT NULL,
    roi_attribution_count INTEGER NOT NULL,
    diagnostics_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS unit_site_reports (
    fight_id INTEGER PRIMARY KEY,
    report_json TEXT NOT NULL,
    FOREIGN KEY (fight_id) REFERENCES analysis_runs(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS opening_summaries (
    fight_id INTEGER NOT NULL,
    player_id INTEGER NOT NULL,
    total_cost INTEGER NOT NULL,
    category_costs_json TEXT NOT NULL,
    style_tags_json TEXT NOT NULL,
    air_tax_json TEXT NOT NULL,
    PRIMARY KEY (fight_id, player_id),
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS opening_purchases (
    fight_id INTEGER NOT NULL,
    ghost_net_id INTEGER NOT NULL,
    linked_unit_net_id INTEGER,
    player_id INTEGER NOT NULL,
    command_s REAL NOT NULL,
    spawn_s REAL,
    unit_type_id INTEGER NOT NULL,
    option_ids_json TEXT NOT NULL,
    unit_name TEXT NOT NULL,
    category TEXT NOT NULL,
    role TEXT NOT NULL,
    unit_kind TEXT NOT NULL,
    cost INTEGER NOT NULL,
    cost_source TEXT NOT NULL,
    x REAL,
    map_z REAL,
    PRIMARY KEY (fight_id, ghost_net_id),
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS roi_estimates (
    fight_id INTEGER NOT NULL,
    net_id INTEGER NOT NULL,
    owner_player_id INTEGER NOT NULL,
    cost INTEGER NOT NULL,
    refund_value REAL NOT NULL,
    supply_kg REAL NOT NULL,
    supply_cost_points REAL NOT NULL,
    net_investment REAL NOT NULL,
    reported_damage REAL NOT NULL,
    direct_hp_damage REAL NOT NULL,
    direct_damage_value REAL NOT NULL,
    confidence_weighted_direct_value REAL NOT NULL,
    residual_estimated_value REAL NOT NULL,
    estimated_damage_value REAL NOT NULL,
    estimated_economic_roi REAL,
    direct_economic_roi REAL,
    attribution_coverage REAL NOT NULL,
    kill_count INTEGER NOT NULL,
    kill_value INTEGER NOT NULL,
    kill_participation REAL NOT NULL,
    method TEXT NOT NULL,
    warnings_json TEXT NOT NULL,
    PRIMARY KEY (fight_id, net_id),
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS engagements (
    engagement_id INTEGER PRIMARY KEY AUTOINCREMENT,
    engagement_key TEXT NOT NULL,
    fight_id INTEGER NOT NULL,
    start_s REAL NOT NULL,
    end_s REAL NOT NULL,
    center_x REAL,
    center_z REAL,
    nearest_objective TEXT,
    alpha_value_committed REAL,
    bravo_value_committed REAL,
    alpha_value_lost REAL,
    bravo_value_lost REAL,
    supply_burned REAL,
    objective_flipped_to INTEGER,
    detail_json TEXT,
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE,
    UNIQUE (fight_id, engagement_key)
);

CREATE TABLE IF NOT EXISTS engagement_events (
    fight_id INTEGER NOT NULL,
    engagement_key TEXT NOT NULL,
    event_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    detail_json TEXT,
    PRIMARY KEY (fight_id, engagement_key, event_id),
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS tactical_alerts (
    alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
    fight_id INTEGER NOT NULL,
    player_id INTEGER,
    alert_type TEXT NOT NULL,
    start_s REAL,
    end_s REAL,
    x REAL,
    z REAL,
    severity TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    FOREIGN KEY (fight_id) REFERENCES matches(fight_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_players_team ON match_players(fight_id, team_id);
CREATE INDEX IF NOT EXISTS idx_units_owner ON unit_lifecycles(fight_id, owner_player_id);
CREATE INDEX IF NOT EXISTS idx_units_type ON unit_lifecycles(fight_id, unit_type_id);
CREATE INDEX IF NOT EXISTS idx_units_death ON unit_lifecycles(fight_id, death_time_unix);
CREATE INDEX IF NOT EXISTS idx_deaths_victim ON unit_deaths(fight_id, victim_net_id);
CREATE INDEX IF NOT EXISTS idx_deaths_killer ON unit_deaths(fight_id, killer_net_id);
CREATE INDEX IF NOT EXISTS idx_alerts_match ON tactical_alerts(fight_id, player_id, start_s);
CREATE INDEX IF NOT EXISTS idx_semantic_entities_kind ON semantic_entities(fight_id, entity_kind);
CREATE INDEX IF NOT EXISTS idx_positions_time ON semantic_positions(fight_id, stream_time_ms);
CREATE INDEX IF NOT EXISTS idx_positions_net_time ON semantic_positions(fight_id, net_id, stream_time_ms);
CREATE INDEX IF NOT EXISTS idx_objectives_time ON objective_events(fight_id, stream_time_ms);
CREATE INDEX IF NOT EXISTS idx_shots_time ON shot_events(fight_id, stream_time_ms);
CREATE INDEX IF NOT EXISTS idx_shots_actor ON shot_events(fight_id, shooter_net_id, stream_time_ms);
CREATE INDEX IF NOT EXISTS idx_damage_time ON damage_events(fight_id, stream_time_ms);
CREATE INDEX IF NOT EXISTS idx_damage_victim ON damage_events(fight_id, victim_net_id, stream_time_ms);
CREATE INDEX IF NOT EXISTS idx_status_time ON status_samples(fight_id, stream_time_ms);
CREATE INDEX IF NOT EXISTS idx_opening_player ON opening_purchases(fight_id, player_id, command_s);
CREATE INDEX IF NOT EXISTS idx_roi_owner ON roi_estimates(fight_id, owner_player_id, estimated_economic_roi);
CREATE INDEX IF NOT EXISTS idx_engagements_match ON engagements(fight_id, start_s);
CREATE INDEX IF NOT EXISTS idx_engagement_events_match ON engagement_events(fight_id, engagement_key);
