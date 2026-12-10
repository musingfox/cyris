// The span of the operator's dashboard, a leaf module so the Analytics client (cf_analytics.js)
// and the registry's series (ops_overview.js) share it without sharing their imports.

// How many UTC days the dashboard draws, of runs and of traffic.
// grade A: a month of daily bars is the longest span that stays legible at the chart's width, and
// the one an operator compares a bad day against.
export const DAILY_DAYS = 30;
