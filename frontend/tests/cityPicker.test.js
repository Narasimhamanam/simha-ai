import assert from "node:assert/strict";
import { test } from "node:test";
import indianCities from "../src/data/indianCities.json" with { type: "json" };
import { CITY_LIMIT, filterCities, toggleCity } from "../src/data/cityPicker.js";

test("city catalogue preserves legacy locations and covers all regions", () => {
  assert.ok(indianCities.length > 200);
  assert.equal(new Set(indianCities.map((city) => city.toLowerCase())).size, indianCities.length);
  for (const city of [
    "Guntur", "Vijayawada", "Amaravati", "Delhi", "Mumbai", "Bengaluru",
    "Kolkata", "Guwahati", "Jammu", "Leh", "Kavaratti", "Sri Vijaya Puram",
  ]) {
    assert.ok(indianCities.includes(city), city);
  }
});

test("city search supports case, padding, spelling aliases and no matches", () => {
  assert.deepEqual(filterCities(indianCities, "  vIjAYaWaDa  "), ["Vijayawada"]);
  assert.deepEqual(filterCities(indianCities, "bangalore"), ["Bengaluru"]);
  assert.deepEqual(filterCities(indianCities, "Port Blair"), ["Sri Vijaya Puram"]);
  assert.deepEqual(filterCities(indianCities, "NotInTheCatalogue"), []);
  assert.equal(filterCities(indianCities, ""), indianCities);
});

test("users can add and remove five distinct cities but not a sixth or unknown city", () => {
  const [first, second, third, fourth, fifth, sixth] = indianCities;
  const selected = [first, second, third, fourth, fifth].reduce(
    (current, city) => toggleCity(current, city, indianCities), [],
  );
  assert.equal(selected.length, CITY_LIMIT);
  assert.deepEqual(toggleCity(selected, sixth, indianCities), selected);
  const remaining = toggleCity(selected, first, indianCities);
  assert.deepEqual(remaining, [second, third, fourth, fifth]);
  assert.deepEqual(toggleCity(remaining, "Unknown", indianCities), remaining);
  assert.deepEqual(toggleCity(remaining, sixth, indianCities), [second, third, fourth, fifth, sixth]);
});
