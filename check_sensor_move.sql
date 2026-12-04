-- WeatherWall outTemp Siting Comparison (2-Stage Relocation)
-- Move 1 (eave -> garden):              2026-12-03 14:00:00 AEST
-- Move 2 (garden -> shaded enclosure):  2026-12-04 11:15:00 AEST
SET time_zone = '+10:00';

SET @move1_ts       = UNIX_TIMESTAMP('2026-12-03 14:00:00'); -- eave -> garden (had morning sun)
SET @move2_ts       = UNIX_TIMESTAMP('2026-12-04 11:15:00'); -- garden -> shaded enclosure
SET @baseline_start = UNIX_TIMESTAMP('2026-11-30 00:00:00'); -- first full day with bar + radiation
SET @before_end     = UNIX_TIMESTAMP('2026-12-03 00:00:00'); -- exclude Dec 3 & Dec 4 transition days
SET @after_start    = UNIX_TIMESTAMP('2026-12-05 00:00:00'); -- first full day in shaded enclosure

SELECT
    FROM_UNIXTIME(@move1_ts) AS move1_eave_to_garden,
    FROM_UNIXTIME(@move2_ts) AS move2_garden_to_enclosure,
    DATE(FROM_UNIXTIME(@baseline_start)) AS rollup_before_from,
    DATE(FROM_UNIXTIME(@before_end - 1)) AS rollup_before_to,
    DATE(FROM_UNIXTIME(@after_start)) AS rollup_after_from;

-- 1. Daily summary (7 days before Move 1 through present, split across all 3 siting phases)
WITH base AS (
    SELECT
        dateTime,
        FROM_UNIXTIME(dateTime) AS local_dt,
        DATE(FROM_UNIXTIME(dateTime)) AS local_date,
        HOUR(FROM_UNIXTIME(dateTime)) AS local_hr,
        CASE
            WHEN dateTime < @move1_ts THEN '1. EAVE'
            WHEN dateTime < @move2_ts THEN '2. GARDEN (sun)'
            ELSE '3. ENCLOSURE (shade)'
        END AS phase,
        (outTemp - 32) * 5.0 / 9.0 AS out_c,
        (extraTemp1 - 32) * 5.0 / 9.0 AS bar_c,
        windSpeed * 1.60934 AS wind_kmh,
        radiation
    FROM archive
    WHERE dateTime >= @move1_ts - (7 * 86400)
      AND outTemp IS NOT NULL
),
stepped AS (
    SELECT
        b.*,
        ABS(
            b.out_c - LAG(b.out_c) OVER (PARTITION BY b.phase ORDER BY b.dateTime)
        ) AS step_delta_c,
        b.dateTime - LAG(b.dateTime) OVER (PARTITION BY b.phase ORDER BY b.dateTime) AS step_sec
    FROM base b
),
daily_peak AS (
    SELECT
        local_date,
        phase,
        DATE_FORMAT(local_dt, '%H:%i') AS peak_time,
        ROW_NUMBER() OVER (
            PARTITION BY local_date, phase
            ORDER BY out_c DESC, dateTime ASC
        ) AS rn
    FROM base
)
SELECT
    s.local_date,
    s.phase,
    COUNT(*) AS rows_n,
    ROUND(MIN(s.out_c), 1) AS min_c,
    ROUND(MAX(s.out_c), 1) AS max_c,
    ROUND(MAX(s.out_c) - MIN(s.out_c), 1) AS swing_c,
    p.peak_time,
    ROUND(AVG(CASE WHEN s.local_hr BETWEEN 6 AND 10 THEN s.out_c - s.bar_c END), 2) AS am_minus_bar_c,
    ROUND(AVG(CASE WHEN s.local_hr BETWEEN 11 AND 15 THEN s.out_c - s.bar_c END), 2) AS midday_minus_bar_c,
    ROUND(AVG(CASE WHEN s.local_hr BETWEEN 10 AND 15 AND s.step_sec <= 600 THEN s.step_delta_c END), 2) AS avg_step_jitter_c,
    ROUND(MAX(CASE WHEN s.local_hr BETWEEN 10 AND 15 AND s.step_sec <= 600 THEN s.step_delta_c END), 2) AS max_step_jump_c,
    ROUND(AVG(CASE WHEN s.local_hr BETWEEN 10 AND 15 THEN s.wind_kmh END), 1) AS midday_wind_kmh,
    ROUND(MAX(s.radiation), 0) AS max_rad_wm2
FROM stepped s
JOIN daily_peak p
  ON p.local_date = s.local_date
 AND p.phase = s.phase
 AND p.rn = 1
GROUP BY s.local_date, s.phase, p.peak_time
ORDER BY s.local_date ASC, FIELD(s.phase, '1. EAVE', '2. GARDEN (sun)', '3. ENCLOSURE (shade)');

-- 2. Clean full-day calm midday rollup (10:00-15:59, wind < 5 km/h)
-- Compares Nov 30-Dec 2 (full eave days) vs. Dec 5+ (full shaded enclosure days)
-- Excludes Dec 3 and Dec 4 entirely so moves and morning sun do not skew averages
WITH base AS (
    SELECT
        dateTime,
        DATE(FROM_UNIXTIME(dateTime)) AS local_date,
        HOUR(FROM_UNIXTIME(dateTime)) AS local_hr,
        CASE
            WHEN dateTime < @before_end THEN 'BEFORE (Nov 30-Dec 2)'
            ELSE 'AFTER (Dec 5+)'
        END AS phase,
        (outTemp - 32) * 5.0 / 9.0 AS out_c,
        (extraTemp1 - 32) * 5.0 / 9.0 AS bar_c,
        windSpeed * 1.60934 AS wind_kmh,
        radiation
    FROM archive
    WHERE outTemp IS NOT NULL
      AND (
          (dateTime >= @baseline_start AND dateTime < @before_end)
          OR dateTime >= @after_start
      )
),
stepped AS (
    SELECT
        b.*,
        ABS(
            b.out_c - LAG(b.out_c) OVER (PARTITION BY b.phase, b.local_date ORDER BY b.dateTime)
        ) AS step_delta_c,
        b.dateTime - LAG(b.dateTime) OVER (PARTITION BY b.phase, b.local_date ORDER BY b.dateTime) AS step_sec
    FROM base b
)
SELECT
    phase,
    COUNT(DISTINCT local_date) AS full_days,
    COUNT(*) AS midday_calm_rows,
    ROUND(AVG(out_c), 2) AS avg_out_c,
    ROUND(MAX(out_c), 2) AS max_out_c,
    ROUND(AVG(out_c - bar_c), 2) AS avg_out_minus_bar_c,
    ROUND(AVG(CASE WHEN step_sec <= 600 THEN step_delta_c END), 3) AS avg_step_jitter_c,
    ROUND(MAX(CASE WHEN step_sec <= 600 THEN step_delta_c END), 2) AS max_step_jump_c,
    ROUND(AVG(wind_kmh), 1) AS avg_wind_kmh,
    ROUND(AVG(radiation), 0) AS avg_rad_wm2
FROM stepped
WHERE local_hr BETWEEN 10 AND 15
  AND (wind_kmh IS NULL OR wind_kmh < 5.0)
GROUP BY phase
ORDER BY FIELD(phase, 'BEFORE (Nov 30-Dec 2)', 'AFTER (Dec 5+)');

-- 3. Morning sun check (06:00-10:59) across all 3 siting locations
-- Dec 3 morning was still under eave; Dec 4 morning was in the sunny garden spot; Dec 5+ is in shaded enclosure
WITH base AS (
    SELECT
        dateTime,
        DATE(FROM_UNIXTIME(dateTime)) AS local_date,
        HOUR(FROM_UNIXTIME(dateTime)) AS local_hr,
        CASE
            WHEN dateTime < @move1_ts THEN '1. EAVE (Nov 30-Dec 3 AM)'
            WHEN dateTime < @move2_ts THEN '2. GARDEN (Dec 4 AM sun)'
            ELSE '3. ENCLOSURE (Dec 5+ AM)'
        END AS phase,
        (outTemp - 32) * 5.0 / 9.0 AS out_c,
        (extraTemp1 - 32) * 5.0 / 9.0 AS bar_c,
        radiation
    FROM archive
    WHERE dateTime >= @baseline_start
      AND outTemp IS NOT NULL
),
stepped AS (
    SELECT
        b.*,
        ABS(
            b.out_c - LAG(b.out_c) OVER (PARTITION BY b.phase, b.local_date ORDER BY b.dateTime)
        ) AS step_delta_c,
        b.dateTime - LAG(b.dateTime) OVER (PARTITION BY b.phase, b.local_date ORDER BY b.dateTime) AS step_sec
    FROM base b
)
SELECT
    phase,
    COUNT(DISTINCT local_date) AS mornings,
    COUNT(*) AS am_rows,
    ROUND(AVG(out_c), 2) AS avg_am_c,
    ROUND(MAX(out_c), 2) AS max_am_c,
    ROUND(AVG(out_c - bar_c), 2) AS avg_am_minus_bar_c,
    ROUND(AVG(CASE WHEN step_sec <= 600 THEN step_delta_c END), 3) AS avg_am_jitter_c,
    ROUND(MAX(CASE WHEN step_sec <= 600 THEN step_delta_c END), 2) AS max_am_jump_c,
    ROUND(AVG(radiation), 0) AS avg_am_rad_wm2
FROM stepped
WHERE local_hr BETWEEN 6 AND 10
GROUP BY phase
ORDER BY FIELD(phase, '1. EAVE (Nov 30-Dec 3 AM)', '2. GARDEN (Dec 4 AM sun)', '3. ENCLOSURE (Dec 5+ AM)');