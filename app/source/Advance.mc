import Toybox.Lang;

//! Decides when you've finished a hole and settled on another tee: you've been
//! near the green (or scored the hole), then spend ADVANCE_FIXES consecutive GPS
//! fixes (about a second each) within ADVANCE_TEE_M of a teeing strip and closer
//! to it than to the green. Tuned on a real round at Narrabundah, where the old
//! 25 m / 15 s rule against the back-tee point caught about 11 of 17 changes.
class AdvanceDetector {

    private const REACHED_GREEN_M = 40;
    private const ADVANCE_TEE_M = 30;
    private const ADVANCE_FIXES = 8;

    public var reached as Boolean = false;
    private var _fixes as Number = 0;

    public function initialize() {
    }

    public function reset() as Void {
        reached = false;
        _fixes = 0;
    }

    //! Feed one GPS fix; true once it's time to move on.
    public function update(toGreen as Number, toTee as Number) as Boolean {
        if (toGreen <= REACHED_GREEN_M) {
            reached = true;
        }
        _fixes = (reached && toTee <= ADVANCE_TEE_M && toTee < toGreen) ? _fixes + 1 : 0;
        return _fixes >= ADVANCE_FIXES;
    }
}
