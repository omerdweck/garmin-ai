import Toybox.Lang;
import Toybox.Test;

//! Run with ./build.sh <model> test, then monkeydo bin/test-<model>.prg <model> -t
(:test)
module RtlTest {
    function runs(text as String) as String {
        var parts = Rtl.split(text);
        var out = "";
        for (var i = 0; i < parts.size(); i++) { out += (i > 0 ? "|" : "") + parts[i]; }
        return out;
    }

    (:test)
    function linesAreCutByDirection(logger as Test.Logger) as Boolean {
        var cases = [
            ["שלום עולם", "שלום| |עולם"],
            ["ה-HRV ירד 12%", "ה|-|HRV| |ירד| |12%"],
            ["לילה קצר, 5:10", "לילה| |קצר|,| |5:10"],
            ["עם Garmin Connect פתוח", "עם| |Garmin Connect| |פתוח"],
            ["אינטרוולים 6x800.", "אינטרוולים| |6x800|."],
            ["שינה (קל)", "שינה| |)|קל|("],     // mirrored, because they are placed right to left
            ["1,350 מתוך 2,200", "1,350| |מתוך| |2,200"],
            ["200 400", "200| |400"],            // two numbers, not one phrase
            ["", ""]
        ] as Array<Array<String>>;
        var ok = true;
        for (var i = 0; i < cases.size(); i++) {
            var got = runs(cases[i][0]);
            if (!got.equals(cases[i][1])) {
                logger.error(got + " <> " + cases[i][1]);
                ok = false;
            }
        }
        return ok;
    }
}
