// The demo settings page's one page script (ADR-0093): the settings page's own script, then the
// tour, over the settings page the build drew. The stand-in for the page's routes,
// static/tour_stub.js, is a classic script in the head that ran before either, so the page's own
// first requests reach it.
import "./settings.js";
import { startTour } from "./tour.js";

startTour();
