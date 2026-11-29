"""Project immutable availability evidence as additional PIT versions."""

SCHEDULE_VERSIONS = """
    SELECT * FROM fra.match_revisions
    UNION ALL
    SELECT e.id,s.namespace,s.match_id,s.raw_id,s.revision,s.local_date,s.source_timezone,
           s.kickoff_utc,s.time_precision,NULL::text,NULL::boolean,'SCHEDULED',s.event_at,
           e.available_at,e.observed_at,'PUBLISHED',e.payload->>'ref'
    FROM fra.historical_evidence e
    JOIN fra.match_revisions s ON (s.namespace,s.id)=(e.namespace,e.schedule_id)
    WHERE e.kind='SCHEDULE'
"""

RESULT_VERSIONS = """
    SELECT * FROM fra.match_results
    UNION ALL
    SELECT e.id,r.namespace,r.match_id,r.raw_id,r.revision,r.local_date,r.source_timezone,
           r.kickoff_utc,r.goals_home,r.goals_away,r.status,r.event_at,e.available_at,e.observed_at,
           CASE e.kind WHEN 'D_PLUS_2' THEN 'CONSERVATIVE_ASSUMPTION' ELSE 'PUBLISHED' END,
           e.payload->>'ref',e.payload->>'policy_version'
    FROM fra.historical_evidence e
    JOIN fra.match_results r ON (r.namespace,r.id)=(e.namespace,e.result_id)
    WHERE e.kind IN ('D_PLUS_2','STRICT_RESULT')
"""

D2_NOT_EXCLUDED = """
    NOT EXISTS (SELECT 1 FROM fra.historical_evidence ex
                WHERE ex.namespace=v.namespace AND ex.match_id=v.match_id AND ex.kind='EXCLUSION')
    AND NOT EXISTS (SELECT 1 FROM fra.match_results alternate
        WHERE alternate.namespace=v.namespace AND alternate.match_id=v.match_id
          AND (alternate.status<>'FINISHED'
               OR (alternate.local_date,alternate.kickoff_utc,alternate.goals_home,
                   alternate.goals_away)
                  IS DISTINCT FROM (v.local_date,v.kickoff_utc,v.goals_home,v.goals_away)))
    AND NOT EXISTS (SELECT 1 FROM fra.match_revisions alternate
        WHERE alternate.namespace=v.namespace AND alternate.match_id=v.match_id
          AND (alternate.status NOT IN ('SCHEDULED','FINISHED')
               OR (alternate.local_date,alternate.kickoff_utc)
                  IS DISTINCT FROM (v.local_date,v.kickoff_utc)))
"""
