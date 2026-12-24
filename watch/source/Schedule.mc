import Toybox.Background;
import Toybox.Lang;
import Toybox.System;
import Toybox.Time;

//! When the background service runs.
//!
//! Battery: there is no repeating timer. The wake event runs once a morning,
//! and the single one-off event the system allows is used either to ask again
//! for last night's data or, if the member turned them on, for a meal reminder.
(:background)
module Schedule {
    const MORNING = "morning";
    const FOOD = "food";
    const RETRY_SECONDS = 10 * 60;

    function wakeEvent() as Void {
        Background.registerForWakeEvent();
    }

    function at(moment as Time.Moment, what as String) as Void {
        // The system refuses anything closer than five minutes to the last run.
        var last = Background.getLastTemporalEventTime();
        if (last != null) {
            var earliest = (last as Time.Moment).add(new Time.Duration(5 * 60 + 5));
            if (moment.lessThan(earliest)) { moment = earliest; }
        }
        try {
            Background.registerForTemporalEvent(moment);
            Store.set(Store.NEXT, what);
        } catch (e) {
            Store.set(Store.NEXT, null);
        }
    }

    function retryMorning() as Void {
        at(Time.now().add(new Time.Duration(RETRY_SECONDS)), MORNING);
    }

    //! The next of the member's own reminder hours, or nothing.
    function nextMeal() as Void {
        if (MORNING.equals(Store.get(Store.NEXT))) { return; }  // the morning goes first
        var home = Store.get(Store.HOME) as Dictionary?;
        var cal = home == null ? null : home["cal"] as Dictionary?;
        var hours = cal == null ? null : cal["hours"] as Array<Number>?;
        if (!Store.flag(Store.FOOD_ON, false) || hours == null || hours.size() == 0) {
            if (FOOD.equals(Store.get(Store.NEXT))) {
                Background.deleteTemporalEvent();
                Store.set(Store.NEXT, null);
            }
            return;
        }
        var now = Time.now();
        var midnight = Time.today();
        var best = null as Time.Moment?;
        for (var i = 0; i < hours.size(); i++) {
            var m = midnight.add(new Time.Duration(hours[i] * 3600));
            if (!m.greaterThan(now)) { m = m.add(new Time.Duration(24 * 3600)); }
            if (best == null || m.lessThan(best)) { best = m; }
        }
        at(best as Time.Moment, FOOD);
    }
}
