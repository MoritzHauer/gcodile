//! Closed string enums of `model.schema.json`, serialized exactly as the schema spells them.

use std::fmt;

use serde::{Deserialize, Serialize};

macro_rules! schema_enum {
    ($(#[$meta:meta])* $name:ident { $($variant:ident => $text:literal),+ $(,)? }) => {
        $(#[$meta])*
        #[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq, Hash)]
        pub enum $name {
            $(
                #[serde(rename = $text)]
                $variant,
            )+
        }

        impl $name {
            /// The string this value has in `model.schema.json` and on the wire.
            #[must_use]
            pub const fn as_str(self) -> &'static str {
                match self {
                    $(Self::$variant => $text,)+
                }
            }

            /// Parse the schema spelling; `None` for any other string.
            #[must_use]
            pub fn parse(text: &str) -> Option<Self> {
                match text {
                    $($text => Some(Self::$variant),)+
                    _ => None,
                }
            }
        }

        impl fmt::Display for $name {
            fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str(self.as_str())
            }
        }
    };
}

schema_enum! {
    /// The machine kind (`Machine.kind`).
    MachineKind { Mill => "mill", Laser => "laser" }
}

schema_enum! {
    /// Who switches the spindle (`MillSpec.spindle_control`).
    SpindleControl { Manual => "manual", Gcode => "gcode" }
}

schema_enum! {
    /// The laser source (`LaserSpec.source`).
    LaserSource { Co2 => "co2", Fiber => "fiber", Diode => "diode" }
}

schema_enum! {
    /// How the laser beam moves (`LaserSpec.motion`).
    LaserMotion { Gantry => "gantry", Galvo => "galvo" }
}

schema_enum! {
    /// The cutter geometry (`Tool.type`).
    ToolType { Flat => "flat", Ball => "ball", Vbit => "vbit" }
}

schema_enum! {
    /// Which side of the contour a profile cuts on (`ProfileSpec.side`).
    ProfileSide { Outside => "outside", Inside => "inside", On => "on" }
}

schema_enum! {
    /// How a tooth meets the wall that stays (`ProfileSpec.direction`, `PocketSpec.direction`), for a spindle that
    /// turns clockwise. Conventional: outside contours counter-clockwise, pocket walls clockwise. Climb: the reverse.
    CutDirection { Conventional => "conventional", Climb => "climb" }
}

schema_enum! {
    /// The marker on an unverified profile value (`Provenance.flag`).
    ProvenanceFlag { Verify => "VERIFY", Estimate => "ESTIMATE" }
}
