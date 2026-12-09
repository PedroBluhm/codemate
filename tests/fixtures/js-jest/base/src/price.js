function price(total, member) {
  if (member) {
    return total * 0.9;
  }
  return total;
}

module.exports = { price };
