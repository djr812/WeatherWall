-- WeatherWall Morning Sun-Hit Check (05:00-09:30 AEST)
-- Defaults to today (AEST), or inspect a specific date with:
--   mysql -u weewx_user -p weewx --table --init-command="SET @check_date='2026-12-04';" < ~/WeatherWall/check_morning_sun.sql
SET time_zone = '+10:00';

SET @check_date = COALESCE(@check_date, CURDATE());
SET @win_start  = UNIX_TIMESTAMP(CONCAT(@check_date, ' 05:00:00'));
SET @win_end    = UNIX_TIMESTAMP(CONCAT(@check_date, ' 09:30:00'));
SET @pad_start  = @win_start - 900; -- 15-min lead-in so 05:00 has 5m and 15m deltas

-- 1. Morning window summary
WITH base AS (
    SELECT
        dateTime,
        FROM_UNIXTIME(dateTime) AS local_dt,
        (outTemp - 32) * 5.0 / 9.0 AS out_c,
        windSpeed * 1.60934 AS wind_kmh,
        radiation
    FROM archive
    WHERE dateTime BETWEEN @pad_start AND @win_end
      AND outTemp IS NOT NULL
),
stepped AS (
    SELECT
        b.*,
        b.out_c - LAG(b.out_c, 1) OVER (ORDER BY b.dateTime) AS raw_d5,
        b.dateTime - LAG(b.dateTime, 1) OVER (ORDER BY b.dateTime) AS sec_5,
        b.out_c - LAG(b.out_c, 3) OVER (ORDER BY b.dateTime) AS raw_d15,
        b.dateTime - LAG(b.dateTime, 3) OVER (ORDER BY b.dateTime) AS sec_15
    FROM base b
),
windowed AS (
    SELECT
        dateTime,
        local_dt,
        out_c,
        wind_kmh,
        radiation,
        CASE WHEN sec_5 <= 600 THEN raw_d5 END AS delta_5m_c,
        CASE WHEN sec_15 <= 1200 THEN raw_d15 END AS delta_15m_c
    FROM stepped
    WHERE dateTime BETWEEN @win_start AND @win_end
),
ranked AS (
    SELECT
        w.*,
        CASE
            WHEN delta_5m_c >= 0.50 AND COALESCE(radiation, 0) >= 100 THEN 1
            WHEN delta_15m_c >= 1.20 AND COALESCE(radiation, 0) >= 100 THEN 1
            WHEN delta_5m_c <= -0.50 AND COALESCE(radiation, 0) >= 100 THEN 1
            ELSE 0
        END AS is_flagged,
        ROW_NUMBER() OVER (ORDER BY delta_5m_c DESC, dateTime ASC) AS jump_rn
    FROM windowed w
)
SELECT
    @check_date AS check_date,
    COUNT(*) AS rows_n,
    ROUND(MIN(out_c), 2) AS min_c,
    ROUND(MAX(out_c), 2) AS max_c,
    ROUND(MAX(out_c) - MIN(out_c), 2) AS rise_c,
    ROUND(MAX(delta_5m_c), 2) AS max_5m_jump_c,
    MAX(CASE WHEN jump_rn = 1 AND delta_5m_c IS NOT NULL THEN DATE_FORMAT(local_dt, '%H:%i') END) AS jump_time,
    ROUND(MAX(delta_15m_c), 2) AS max_15m_rise_c,
    ROUND(MAX(radiation), 0) AS max_rad_wm2,
    ROUND(AVG(wind_kmh), 1) AS avg_wind_kmh,
    SUM(is_flagged) AS flagged_rows
FROM ranked;

-- 2. Full 5-minute trace (05:00-09:30 AEST)
WITH base AS (
    SELECT
        dateTime,
        FROM_UNIXTIME(dateTime) AS local_dt,
        (outTemp - 32) * 5.0 / 9.0 AS out_c,
        (extraTemp1 - 32) * 5.0 / 9.0 AS bar_c,
        windSpeed * 1.60934 AS wind_kmh,
        windGust * 1.60934 AS gust_kmh,
        radiation
    FROM archive
    WHERE dateTime BETWEEN @pad_start AND @win_end
      AND outTemp IS NOT NULL
),
stepped AS (
    SELECT
        b.*,
        b.out_c - LAG(b.out_c, 1) OVER (ORDER BY b.dateTime) AS raw_d5,
        b.dateTime - LAG(b.dateTime, 1) OVER (ORDER BY b.dateTime) AS sec_5,
        b.out_c - LAG(b.out_c, 3) OVER (ORDER BY b.dateTime) AS raw_d15,
        b.dateTime - LAG(b.dateTime, 3) OVER (ORDER BY b.dateTime) AS sec_15,
        b.radiation - LAG(b.radiation, 1) OVER (ORDER BY b.dateTime) AS raw_rad_d5
    FROM base b
),
windowed AS (
    SELECT
        dateTime,
        local_dt,
        out_c,
        bar_c,
        wind_kmh,
        gust_kmh,
        radiation,
        CASE WHEN sec_5 <= 600 THEN raw_d5 END AS delta_5m_c,
        CASE WHEN sec_15 <= 1200 THEN raw_d15 END AS delta_15m_c,
        CASE WHEN sec_5 <= 600 THEN raw_rad_d5 END AS rad_delta
    FROM stepped
    WHERE dateTime BETWEEN @win_start AND @win_end
)
SELECT
    DATE_FORMAT(local_dt, '%H:%i') AS time_aest,
    ROUND(out_c, 2) AS out_c,
    ROUND(delta_5m_c, 2) AS d5m_c,
    ROUND(delta_15m_c, 2) AS d15m_c,
    ROUND(bar_c, 2) AS bar_c,
    ROUND(out_c - bar_c, 2) AS out_vs_bar,
    ROUND(radiation, 0) AS rad_wm2,
    ROUND(rad_delta, 0) AS rad_d5m,
    ROUND(wind_kmh, 1) AS wind_kmh,
    ROUND(gust_kmh, 1) AS gust_kmh,
    CASE
        WHEN delta_5m_c >= 0.50 AND COALESCE(radiation, 0) >= 100 THEN 'SUN SPIKE?'
        WHEN delta_15m_c >= 1.20 AND COALESCE(radiation, 0) >= 100 THEN 'RAPID RISE'
        WHEN delta_5m_c <= -0.50 AND COALESCE(radiation, 0) >= 100 THEN 'SHARP DROP'
        ELSE ''
    END AS flag
FROM windowed
ORDER BY dateTime ASC;