import Toybox.Application;
import Toybox.Lang;
import Toybox.System;
import Toybox.Time;

//! What the app keeps on the watch. Shared by the app, the glance and the background service.
(:background, :glance)
module Store {
    const TOKEN = "token";       // this watch's own secret, once linked
    const HOME = "home";         // the last /home answer
    const HOME_AT = "homeAt";    // when it arrived, epoch seconds
    const QUEUE = "queue";       // meals logged and not yet confirmed by the server
    const ALERTED = "alerted";   // the date of the last alert, so a morning has one
    const TRIES = "tries";       // how many times this morning asked for the night's data
    const NEXT = "next";         // what the registered temporal event is for
    const ALERTS_ON = "alertsOn";
    const FOOD_ON = "foodOn";

    function get(key as String) as Application.PropertyValueType {
        return Application.Storage.getValue(key) as Application.PropertyValueType;
    }

    function set(key as String, value) as Void {
        if (value == null) {
            Application.Storage.deleteValue(key);
        } else {
            Application.Storage.setValue(key, value);
        }
    }

    function flag(key as String, byDefault as Boolean) as Boolean {
        var v = get(key);
        return v == null ? byDefault : v as Boolean;
    }

    function linked() as Boolean {
        return get(TOKEN) != null;
    }

    function today() as String {
        var i = Time.Gregorian.info(Time.now(), Time.FORMAT_SHORT);
        return i.year.format("%04d") + "-" + (i.month as Number).format("%02d") + "-" + i.day.format("%02d");
    }

    //! The last home answer, or null when it isn't from today: yesterday's advice is worse than none.
    function homeToday() as Dictionary? {
        var h = get(HOME) as Dictionary?;
        return h != null && today().equals(h["date"]) ? h : null;
    }

    function saveHome(home as Dictionary) as Void {
        set(HOME, home);
        set(HOME_AT, Time.now().value());
    }

    //! Calories logged today that the server has not confirmed yet.
    function waitingToday() as Number {
        var q = get(QUEUE) as Array<Dictionary>?;
        var sum = 0;
        for (var i = 0; q != null && i < q.size(); i++) {
            if (today().equals(q[i]["date"])) { sum += q[i]["kcal"] as Number; }
        }
        return sum;
    }

    //! Disconnected on the website: forget everything that belonged to the account.
    function unlink() as Void {
        set(TOKEN, null);
        set(HOME, null);
        set(HOME_AT, null);
        set(QUEUE, null);
        set(NEXT, null);
    }
}
