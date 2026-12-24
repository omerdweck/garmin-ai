import Toybox.Audio;
import Toybox.Communications;
import Toybox.Graphics;
import Toybox.Lang;
import Toybox.System;
import Toybox.Timer;
import Toybox.WatchUi;

//! Speaking to the app, on the models that let apps use the microphone.
module Voice {
    //! The microphone button exists only when both the watch and the server can handle it.
    function available() as Boolean {
        var home = Model.home();
        return home != null && home["voice"] == true && format() != null;
    }

    //! The smallest recording the watch offers: it travels over Bluetooth.
    function format() as Dictionary? {
        if (!(Toybox has :Audio) || !(Audio has :Capture)) { return null; }
        var options = [
            { :containerFormat => Audio.CONTAINER_OGG, :codec => Audio.CODEC_OPUS, :frequency => Audio.FREQ_16_KHZ, :channels => Audio.CHANNEL_MONO },
            { :containerFormat => Audio.CONTAINER_OGG, :codec => Audio.CODEC_OPUS, :frequency => Audio.FREQ_24_KHZ, :channels => Audio.CHANNEL_MONO },
            { :containerFormat => Audio.CONTAINER_WAV, :codec => Audio.CODEC_LPCM, :frequency => Audio.FREQ_8_KHZ, :channels => Audio.CHANNEL_MONO },
            { :containerFormat => Audio.CONTAINER_WAV, :codec => Audio.CODEC_LPCM, :frequency => Audio.FREQ_16_KHZ, :channels => Audio.CHANNEL_MONO }
        ];
        for (var i = 0; i < options.size(); i++) {
            if (Audio.Capture.isFormatSupported(options[i] as Audio.AudioFormat)) { return options[i]; }
        }
        return null;
    }
}

//! Record, understand, confirm. Nothing is asked or logged before the member sees what was heard.
class VoicePage extends Page {
    const MAX_SECONDS = 12;

    hidden var mode as String;
    hidden var state as Symbol = :record;
    hidden var left as Number = MAX_SECONDS;
    hidden var timer as Timer.Timer = new Timer.Timer();
    hidden var audio as ByteArray = []b;
    hidden var type as String = "audio/ogg";
    hidden var heard as String = "";
    hidden var kcal as Number? = null;

    static function push(mode as String) as Void { open(new VoicePage(mode)); }

    function initialize(m as String) {
        Page.initialize();
        mode = m;
        record();
    }

    hidden function record() as Void {
        audio = []b;
        left = MAX_SECONDS;
        state = :record;
        var f = Voice.format() as Dictionary;
        type = f[:containerFormat] == Audio.CONTAINER_OGG ? "audio/ogg" : "audio/wav";
        try {
            Audio.Capture.initializeAudioCapture(self as Audio.Capture.Callbacks, {
                :format => f as Audio.AudioFormat,
                :windowFilledBehavior => Audio.Capture.WINDOW_FILLED_CONTINUE
            });
            Audio.Capture.start();
            buzz();
            timer.start(method(:tick), 1000, true);
        } catch (e) {
            fail(Rez.Strings.NoMic);
        }
    }

    function tick() as Void {
        left--;
        if (left <= 0) { finish(); } else { changed(); }
    }

    hidden function finish() as Void {
        if (state != :record) { return; }
        timer.stop();
        state = :wait;
        Audio.Capture.stop();  // the last piece arrives in onData, then onComplete
        restart();
    }

    function onData(data as ByteArray) as Void { audio.addAll(data); }

    function onError(error as Audio.Capture.Error) as Void {
        timer.stop();
        fail(Rez.Strings.NoMic);
    }

    function onComplete() as Void {
        if (state != :wait) { return; }
        Communications.makeWebRequest(
            Config.HOST + "/api/watch/voice?mode=" + mode,
            null,
            {
                :method => Communications.HTTP_REQUEST_METHOD_POST,
                :headers => Api.headers(type),
                :body => audio,
                :responseType => Communications.HTTP_RESPONSE_CONTENT_TYPE_JSON
            },
            method(:onAnswer)
        );
        audio = []b;
    }

    function onAnswer(code as Number, data as Dictionary or String or Null) as Void {
        if (!Model.reached(code) && code == 401) { return; }
        if (code == 200 && data instanceof Dictionary) {
            if ("pending".equals(data["state"])) {
                Api.get("job/" + data["job"], method(:onAnswer));
                return;
            }
            var r = data["result"] as Dictionary;
            heard = r["text"] as String;
            kcal = r["kcal"] as Number?;
            state = r["ok"] == true ? :heard : :failed;
            buzz();
            restart();
        } else {
            fail(code <= 0 ? Rez.Strings.NoConnectionHelp : Rez.Strings.Trouble);
        }
    }

    hidden function fail(why as ResourceId) as Void {
        heard = str(why);
        state = :failed;
        restart();
    }

    function onHide() as Void {
        timer.stop();
        if (state == :record) {
            state = :failed;
            Audio.Capture.stop();
        }
    }

    function build() as Array<Block> {
        if (state == :record) {
            return [Block.title(str(Rez.Strings.Listening), Theme.accent), Block.number(left.format("%d")),
                Block.note(str("food".equals(mode) ? Rez.Strings.SayFoodHelp : Rez.Strings.RecordHelp)),
                Block.row(str(Rez.Strings.Finish), null, :finish)] as Array<Block>;
        }
        if (state == :wait) { return [Block.gap(), Block.gap(), Block.para(str(Rez.Strings.Understanding))] as Array<Block>; }
        var out = [Block.para(heard)] as Array<Block>;
        if (state == :heard && "food".equals(mode)) {
            if (kcal != null && kcal > 0) {
                out.add(Block.number(thousands(kcal as Number)));
                out.add(Block.row(str(Rez.Strings.LogIt), null, :log));
            }
            out.add(Block.row(str(Rez.Strings.OtherAmount), null, :other));
        } else if (state == :heard) {
            out.add(Block.row(str(Rez.Strings.Send), null, :send));
        }
        out.add(Block.row(str(Rez.Strings.RecordAgain), null, :again));
        return out;
    }

    function act(id) as Void {
        if (id == :finish) { finish(); }
        else if (id == :again) { record(); restart(); }
        else if (id == :send) { swap(new AnswerPage(heard)); }
        else if (id == :log) {
            Model.log(kcal as Number);
            WatchUi.popView(WatchUi.SLIDE_IMMEDIATE);
        } else {
            WatchUi.popView(WatchUi.SLIDE_IMMEDIATE);
            NumberView.push(kcal != null && kcal > 0 ? kcal as Number : 500);
        }
    }
}
