// A trip's rules in plain words, by the field that holds them (ruled_out.py).
import { airlineName } from "@/lib/airlines";
import { Window } from "@/lib/api";
import { list, plural, windowText } from "@/lib/format";
import { stopsRule } from "@/lib/trips";

const flight = (field: string) => (field.startsWith("outbound") ? "there" : "home");
const airlines = (v: unknown) => (v as string[]).map(airlineName);
const rule = (field: string) => field.split(".")[1];

/** The rule itself: "At least 48 hours there" */
export function ruleText(field: string, v: unknown): string {
  switch (rule(field)) {
    case "min_hours_at_destination": return `At least ${plural(v as number, "hour")} there`;
    case "max_stops": return stopsRule(v as number);
    case "max_duration_hours": return `At most ${plural(v as number, "hour")} each way`;
    case "depart_between": return `Flight ${flight(field)} leaves ${windowText(v as Window)}`;
    case "arrive_between": return `Flight ${flight(field)} lands ${windowText(v as Window)}`;
    case "arrive_same_day": return `Flight ${flight(field)} lands the day it leaves`;
    case "same_home_airport": return "Home to the airport you left from";
    case "other_city_home": return "Home from the city you land in";
    case "exclude_carriers": return `Not on ${list(airlines(v))}`;
    case "only_carriers": return `Only on ${list(airlines(v))}`;
    case "carry_on_required": return "Carry-on included in the lowest fare";
    default: return field;
  }
}

/** After "16 flight options found, but": for a rule that every option breaks. */
export function unmetText(field: string, v: unknown, city: string): string {
  switch (rule(field)) {
    case "min_hours_at_destination": return `none give you ${plural(v as number, "hour")} in ${city}`;
    case "max_stops": return v ? `all have more than ${plural(v as number, "stop")} on one flight` : "none are nonstop both ways";
    case "max_duration_hours": return `all take more than ${plural(v as number, "hour")} one way`;
    case "depart_between": return `no flight ${flight(field)} leaves ${windowText(v as Window)}`;
    case "arrive_between": return `no flight ${flight(field)} lands ${windowText(v as Window)}`;
    case "arrive_same_day": return `every flight ${flight(field)} lands on another day`;
    case "same_home_airport": return "none come home to the airport they left from";
    case "other_city_home": return "all fly home from another city";
    case "exclude_carriers": return "all are on an airline you never fly";
    case "only_carriers": return `none use only ${list(airlines(v))}`;
    default: return "none fit all your rules";
  }
}

/** The button that loosens the rule to `v`. `was` is what it is now. */
export function fixText(field: string, v: unknown, was: unknown): string {
  switch (rule(field)) {
    case "min_hours_at_destination": return v ? `Allow ${plural(v as number, "hour")} or more` : "Allow any length of stay";
    case "max_stops": return `Allow up to ${plural(v as number, "stop")}`;
    case "max_duration_hours": return `Allow up to ${plural(v as number, "hour")} each way`;
    case "depart_between": return `Let the flight ${flight(field)} leave any time`;
    case "arrive_between": return `Let the flight ${flight(field)} land any time`;
    case "arrive_same_day": return `Let the flight ${flight(field)} land another day`;
    case "same_home_airport": return "Allow another airport home";
    case "other_city_home": return "Allow flying home from another city";
    case "only_carriers": return (v as string[]).length ? `Also allow ${list(airlines((v as string[]).filter((c) => !(was as string[]).includes(c))))}` : "Allow any airline";
    case "exclude_carriers": return `Allow ${list(airlines((was as string[]).filter((c) => !(v as string[]).includes(c))))}`;
    default: return "Change this rule";
  }
}
