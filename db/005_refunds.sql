-- Sample orders. The real dates are counted back from today, so the orders never get too old.
CREATE TABLE IF NOT EXISTS orders (
    id              TEXT PRIMARY KEY,
    items           TEXT NOT NULL,
    price_inr       INT NOT NULL CHECK (price_inr > 0),
    status          TEXT NOT NULL CHECK (status IN ('delivered', 'never_came', 'on_the_way')),
    due_days_ago    INT NOT NULL CHECK (due_days_ago >= 0),
    due_time        TIME NOT NULL,
    -- Only a delivered order has this. Below 0 means it came early.
    minutes_late    INT,
    problem         TEXT CHECK (problem IN ('missing', 'wrong')),
    problem_item    TEXT,
    problem_price_inr INT CHECK (problem_price_inr > 0 AND problem_price_inr <= price_inr),
    CHECK ((status = 'delivered') = (minutes_late IS NOT NULL)),
    CHECK ((problem IS NULL) = (problem_item IS NULL)),
    CHECK ((problem IS NULL) = (problem_price_inr IS NULL))
);

-- The primary key allows one refund per order for each visitor and day.
CREATE TABLE IF NOT EXISTS refunds (
    visitor     TEXT NOT NULL,
    day         DATE NOT NULL,
    order_id    TEXT NOT NULL REFERENCES orders(id),
    amount_inr  INT NOT NULL CHECK (amount_inr > 0),
    reason      TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('refunded', 'waiting_for_human')),
    session     TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (visitor, day, order_id)
);

INSERT INTO orders (id, items, price_inr, status, due_days_ago, due_time, minutes_late,
    problem, problem_item, problem_price_inr)
VALUES
    ('ORD-101', 'Paneer Butter Masala, 2 Butter Naan', 380, 'delivered', 1, '20:15', 5, NULL, NULL, NULL),
    ('ORD-102', 'Chicken Biryani, Raita', 320, 'delivered', 2, '13:30', 75, NULL, NULL, NULL),
    ('ORD-103', '2 Masala Dosa', 240, 'never_came', 1, '09:00', NULL, NULL, NULL, NULL),
    ('ORD-104', 'Margherita Pizza, Garlic Bread', 450, 'delivered', 3, '21:00', 10, 'missing', 'Garlic Bread', 130),
    ('ORD-105', 'Veg Thali', 260, 'delivered', 2, '14:00', 0, 'wrong', 'Veg Thali', 260),
    ('ORD-106', 'Family Biryani Pack', 1450, 'never_came', 1, '20:30', NULL, NULL, NULL, NULL),
    ('ORD-107', '2 Large Farmhouse Pizza', 980, 'delivered', 4, '19:45', 95, NULL, NULL, NULL),
    ('ORD-108', 'Chole Bhature', 180, 'delivered', 1, '12:15', 60, NULL, NULL, NULL),
    ('ORD-109', 'Veg Hakka Noodles', 220, 'never_came', 10, '20:00', NULL, NULL, NULL, NULL),
    ('ORD-110', 'Momo Platter', 500, 'never_came', 7, '18:30', NULL, NULL, NULL, NULL),
    ('ORD-111', 'Idli Sambar', 150, 'on_the_way', 0, '20:00', NULL, NULL, NULL, NULL),
    ('ORD-112', '4 Burger Meals, Large Fries', 1200, 'delivered', 2, '20:45', 20, 'missing', 'Large Fries', 110)
ON CONFLICT (id) DO NOTHING;
