function price(total, member) {
  if (total < 0) {
    throw new Error("total must not be negative");
  }
  if (total > 1000 && member) {
    return total * 0.8;
  }
  if (member) {
    return total * 0.9;
  }
  return total;
}

module.exports = { price };
