import Toybox.Communications;
import Toybox.Lang;

//! Requests to our server. Every answer is small JSON; the watch never talks to Claude or Garmin itself.
(:background)
module Api {
    function get(path as String, done as Method(code as Number, data as Dictionary or String or Null) as Void) as Void {
        send(path, null, Communications.HTTP_REQUEST_METHOD_GET, done);
    }

    function post(path as String, body as Dictionary, done as Method(code as Number, data as Dictionary or String or Null) as Void) as Void {
        send(path, body, Communications.HTTP_REQUEST_METHOD_POST, done);
    }

    function headers(type) as Dictionary {
        var h = {} as Dictionary;
        if (type != null) { h["Content-Type"] = type; }
        var token = Store.get(Store.TOKEN);
        if (token != null) { h["Authorization"] = "Bearer " + token; }
        return h;
    }

    function send(path as String, body as Dictionary?, method as Communications.HttpRequestMethod, done as Method) as Void {
        Communications.makeWebRequest(
            Config.HOST + "/api/watch/" + path,
            body as Dictionary<Object, Object>?,
            {
                :method => method,
                :headers => headers(body == null ? null : Communications.REQUEST_CONTENT_TYPE_JSON),
                :responseType => Communications.HTTP_RESPONSE_CONTENT_TYPE_JSON
            },
            done
        );
    }
}
