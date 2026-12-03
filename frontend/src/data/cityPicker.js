export const CITY_LIMIT = 5;

// Accept familiar names in search, but submit only the canonical catalogue entry.
const CITY_ALIASES = {
  Ahilyanagar: "Ahmednagar",
  Ballari: "Bellary",
  Belagavi: "Belgaum",
  Bengaluru: "Bangalore",
  "Chhatrapati Sambhajinagar": "Aurangabad",
  Gurugram: "Gurgaon",
  "Hubballi-Dharwad": "Hubli Dharwad",
  Kadapa: "Cuddapah",
  Kalaburagi: "Gulbarga",
  Kochi: "Cochin",
  Kolkata: "Calcutta",
  Mangaluru: "Mangalore",
  Mumbai: "Bombay",
  Mysuru: "Mysore",
  Prayagraj: "Allahabad",
  Rajahmundry: "Rajamahendravaram",
  Shivamogga: "Shimoga",
  "Sri Vijaya Puram": "Port Blair",
  Thiruvananthapuram: "Trivandrum",
  Tiruchirappalli: "Trichy Tiruchi",
  Tumakuru: "Tumkur",
  Vadodara: "Baroda",
  Vijayapura: "Bijapur",
  Visakhapatnam: "Vizag",
};

export function filterCities(catalog, query) {
  const normalized = query.toLowerCase().trim().replace(/\s+/g, " ");
  if (!normalized) return catalog;
  return catalog.filter((city) => (
    city.toLowerCase().includes(normalized)
    || CITY_ALIASES[city]?.toLowerCase().includes(normalized)
  ));
}

export function toggleCity(selected, city, catalog) {
  if (selected.includes(city)) return selected.filter((item) => item !== city);
  if (selected.length >= CITY_LIMIT || !catalog.includes(city)) return selected;
  return [...selected, city];
}
