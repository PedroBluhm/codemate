const { price } = require("../src/price");

test("members pay less", () => {
  expect(price(100, true)).toBe(90);
  expect(price(100, false)).toBe(100);
});

test("big member orders pay less again", () => {
  expect(price(2000, true)).toBe(1600);
});
