-- Business schema for the demo company "Bharat Bazaar" (synthetic data).
-- 30 tables across sales, catalog, inventory, support, HR, marketing and finance,
-- so that retrieving the *relevant* tables actually matters (RAG is not decoration).

CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS kb;   -- knowledge base for RAG; the read-only role gets no access to it

-- ---------- customers & sales ----------
CREATE TABLE customers (
    customer_id    SERIAL PRIMARY KEY,
    first_name     TEXT NOT NULL,
    last_name      TEXT NOT NULL,
    email          TEXT NOT NULL,
    phone          TEXT,
    password_hash  TEXT NOT NULL,
    signup_date    DATE NOT NULL,
    city           TEXT,
    state          TEXT,
    country        TEXT NOT NULL DEFAULT 'India',
    loyalty_tier   TEXT NOT NULL DEFAULT 'bronze',
    is_active      BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE addresses (
    address_id    SERIAL PRIMARY KEY,
    customer_id   INT NOT NULL REFERENCES customers(customer_id),
    line1         TEXT NOT NULL,
    city          TEXT NOT NULL,
    state         TEXT NOT NULL,
    postal_code   TEXT NOT NULL,
    country       TEXT NOT NULL DEFAULT 'India',
    address_type  TEXT NOT NULL
);

CREATE TABLE categories (
    category_id         SERIAL PRIMARY KEY,
    category_name       TEXT NOT NULL,
    parent_category_id  INT REFERENCES categories(category_id)
);

CREATE TABLE suppliers (
    supplier_id    SERIAL PRIMARY KEY,
    supplier_name  TEXT NOT NULL,
    country        TEXT NOT NULL,
    rating         NUMERIC(2,1),
    contact_email  TEXT
);

CREATE TABLE products (
    product_id    SERIAL PRIMARY KEY,
    product_name  TEXT NOT NULL,
    category_id   INT NOT NULL REFERENCES categories(category_id),
    sku           TEXT NOT NULL,
    list_price    NUMERIC(10,2) NOT NULL,
    cost_price    NUMERIC(10,2) NOT NULL,
    is_active     BOOLEAN NOT NULL DEFAULT TRUE,
    created_at    DATE NOT NULL,
    description   TEXT
);

CREATE TABLE product_suppliers (
    product_id      INT NOT NULL REFERENCES products(product_id),
    supplier_id     INT NOT NULL REFERENCES suppliers(supplier_id),
    lead_time_days  INT NOT NULL,
    PRIMARY KEY (product_id, supplier_id)
);

CREATE TABLE coupons (
    coupon_id         SERIAL PRIMARY KEY,
    code              TEXT NOT NULL,
    discount_percent  INT NOT NULL,
    valid_from        DATE NOT NULL,
    valid_to          DATE NOT NULL,
    is_active         BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE orders (
    order_id             SERIAL PRIMARY KEY,
    customer_id          INT NOT NULL REFERENCES customers(customer_id),
    order_date           DATE NOT NULL,
    status               TEXT NOT NULL,
    shipping_address_id  INT REFERENCES addresses(address_id),
    shipping_fee         NUMERIC(8,2) NOT NULL DEFAULT 0,
    order_total          NUMERIC(12,2)
);

CREATE TABLE order_items (
    order_item_id     SERIAL PRIMARY KEY,
    order_id          INT NOT NULL REFERENCES orders(order_id),
    product_id        INT NOT NULL REFERENCES products(product_id),
    quantity          INT NOT NULL,
    unit_price        NUMERIC(10,2) NOT NULL,
    discount_percent  INT NOT NULL DEFAULT 0
);

CREATE TABLE order_coupons (
    order_id   INT NOT NULL REFERENCES orders(order_id),
    coupon_id  INT NOT NULL REFERENCES coupons(coupon_id),
    PRIMARY KEY (order_id, coupon_id)
);

CREATE TABLE payments (
    payment_id      SERIAL PRIMARY KEY,
    order_id        INT NOT NULL REFERENCES orders(order_id),
    payment_method  TEXT NOT NULL,
    amount          NUMERIC(12,2) NOT NULL,
    payment_status  TEXT NOT NULL,
    paid_at         TIMESTAMP
);

CREATE TABLE invoices (
    invoice_id      SERIAL PRIMARY KEY,
    order_id        INT NOT NULL REFERENCES orders(order_id),
    invoice_date    DATE NOT NULL,
    due_date        DATE NOT NULL,
    amount          NUMERIC(12,2) NOT NULL,
    invoice_status  TEXT NOT NULL
);

-- ---------- fulfilment & inventory ----------
CREATE TABLE warehouses (
    warehouse_id    SERIAL PRIMARY KEY,
    warehouse_name  TEXT NOT NULL,
    city            TEXT NOT NULL,
    state           TEXT NOT NULL,
    capacity_units  INT NOT NULL
);

CREATE TABLE shipments (
    shipment_id      SERIAL PRIMARY KEY,
    order_id         INT NOT NULL REFERENCES orders(order_id),
    warehouse_id     INT NOT NULL REFERENCES warehouses(warehouse_id),
    carrier          TEXT NOT NULL,
    shipped_date     DATE NOT NULL,
    delivered_date   DATE,
    shipment_status  TEXT NOT NULL
);

CREATE TABLE returns (
    return_id      SERIAL PRIMARY KEY,
    order_item_id  INT NOT NULL REFERENCES order_items(order_item_id),
    return_date    DATE NOT NULL,
    reason         TEXT NOT NULL,
    refund_amount  NUMERIC(10,2) NOT NULL,
    return_status  TEXT NOT NULL
);

CREATE TABLE inventory (
    product_id        INT NOT NULL REFERENCES products(product_id),
    warehouse_id      INT NOT NULL REFERENCES warehouses(warehouse_id),
    quantity_on_hand  INT NOT NULL,
    reorder_level     INT NOT NULL,
    PRIMARY KEY (product_id, warehouse_id)
);

CREATE TABLE stock_movements (
    movement_id    SERIAL PRIMARY KEY,
    product_id     INT NOT NULL REFERENCES products(product_id),
    warehouse_id   INT NOT NULL REFERENCES warehouses(warehouse_id),
    movement_type  TEXT NOT NULL,
    quantity       INT NOT NULL,
    movement_date  DATE NOT NULL
);

CREATE TABLE purchase_orders (
    po_id         SERIAL PRIMARY KEY,
    supplier_id   INT NOT NULL REFERENCES suppliers(supplier_id),
    warehouse_id  INT NOT NULL REFERENCES warehouses(warehouse_id),
    order_date    DATE NOT NULL,
    expected_date DATE NOT NULL,
    status        TEXT NOT NULL
);

CREATE TABLE purchase_order_items (
    po_item_id  SERIAL PRIMARY KEY,
    po_id       INT NOT NULL REFERENCES purchase_orders(po_id),
    product_id  INT NOT NULL REFERENCES products(product_id),
    quantity    INT NOT NULL,
    unit_cost   NUMERIC(10,2) NOT NULL
);

CREATE TABLE product_price_history (
    history_id  SERIAL PRIMARY KEY,
    product_id  INT NOT NULL REFERENCES products(product_id),
    old_price   NUMERIC(10,2) NOT NULL,
    new_price   NUMERIC(10,2) NOT NULL,
    changed_on  DATE NOT NULL
);

-- ---------- engagement ----------
CREATE TABLE reviews (
    review_id    SERIAL PRIMARY KEY,
    product_id   INT NOT NULL REFERENCES products(product_id),
    customer_id  INT NOT NULL REFERENCES customers(customer_id),
    rating       INT NOT NULL CHECK (rating BETWEEN 1 AND 5),
    review_text  TEXT,
    review_date  DATE NOT NULL
);

CREATE TABLE wishlists (
    customer_id  INT NOT NULL REFERENCES customers(customer_id),
    product_id   INT NOT NULL REFERENCES products(product_id),
    added_date   DATE NOT NULL,
    PRIMARY KEY (customer_id, product_id)
);

CREATE TABLE web_sessions (
    session_id     SERIAL PRIMARY KEY,
    customer_id    INT REFERENCES customers(customer_id),
    session_start  TIMESTAMP NOT NULL,
    device_type    TEXT NOT NULL,
    traffic_source TEXT NOT NULL,
    pages_viewed   INT NOT NULL
);

CREATE TABLE loyalty_transactions (
    txn_id       SERIAL PRIMARY KEY,
    customer_id  INT NOT NULL REFERENCES customers(customer_id),
    order_id     INT REFERENCES orders(order_id),
    points       INT NOT NULL,
    txn_type     TEXT NOT NULL,
    txn_date     DATE NOT NULL
);

CREATE TABLE marketing_campaigns (
    campaign_id    SERIAL PRIMARY KEY,
    campaign_name  TEXT NOT NULL,
    channel        TEXT NOT NULL,
    start_date     DATE NOT NULL,
    end_date       DATE NOT NULL,
    budget         NUMERIC(12,2) NOT NULL
);

CREATE TABLE campaign_customers (
    campaign_id  INT NOT NULL REFERENCES marketing_campaigns(campaign_id),
    customer_id  INT NOT NULL REFERENCES customers(customer_id),
    sent_at      DATE NOT NULL,
    clicked      BOOLEAN NOT NULL,
    converted    BOOLEAN NOT NULL,
    PRIMARY KEY (campaign_id, customer_id)
);

-- ---------- support & HR ----------
CREATE TABLE departments (
    department_id    SERIAL PRIMARY KEY,
    department_name  TEXT NOT NULL,
    location         TEXT NOT NULL,
    budget           NUMERIC(14,2) NOT NULL
);

CREATE TABLE employees (
    employee_id    SERIAL PRIMARY KEY,
    first_name     TEXT NOT NULL,
    last_name      TEXT NOT NULL,
    email          TEXT NOT NULL,
    department_id  INT NOT NULL REFERENCES departments(department_id),
    manager_id     INT REFERENCES employees(employee_id),
    job_title      TEXT NOT NULL,
    hire_date      DATE NOT NULL,
    salary         NUMERIC(12,2) NOT NULL
);

CREATE TABLE support_tickets (
    ticket_id            SERIAL PRIMARY KEY,
    customer_id          INT NOT NULL REFERENCES customers(customer_id),
    order_id             INT REFERENCES orders(order_id),
    assigned_employee_id INT REFERENCES employees(employee_id),
    category             TEXT NOT NULL,
    priority             TEXT NOT NULL,
    status               TEXT NOT NULL,
    created_at           TIMESTAMP NOT NULL,
    resolved_at          TIMESTAMP
);

CREATE TABLE ticket_messages (
    message_id    SERIAL PRIMARY KEY,
    ticket_id     INT NOT NULL REFERENCES support_tickets(ticket_id),
    sender_type   TEXT NOT NULL,
    message_text  TEXT NOT NULL,
    sent_at       TIMESTAMP NOT NULL
);

-- ---------- knowledge base used by RAG (separate schema, admin-only) ----------
CREATE TABLE kb.documents (
    id         SERIAL PRIMARY KEY,
    kind       TEXT NOT NULL CHECK (kind IN ('schema','glossary','example')),
    name       TEXT NOT NULL,
    content    TEXT NOT NULL,
    meta       JSONB NOT NULL DEFAULT '{}'::jsonb,
    embedding  vector(768),
    tsv        tsvector GENERATED ALWAYS AS (to_tsvector('english', name || ' ' || content)) STORED
);
CREATE INDEX documents_tsv_idx ON kb.documents USING GIN (tsv);
CREATE INDEX documents_embedding_idx ON kb.documents USING hnsw (embedding vector_cosine_ops);

-- ---------- descriptions (these feed the RAG index) ----------
COMMENT ON TABLE customers IS 'Registered shoppers. One row per customer with signup date, location and loyalty tier.';
COMMENT ON TABLE addresses IS 'Shipping and billing addresses saved by customers.';
COMMENT ON TABLE categories IS 'Product category tree. Top-level categories have no parent; products belong to leaf categories.';
COMMENT ON TABLE suppliers IS 'Vendors that supply products to the company, with country and quality rating.';
COMMENT ON TABLE products IS 'Catalog of items for sale with list price, cost price and active flag.';
COMMENT ON TABLE product_suppliers IS 'Which suppliers can supply which products, with lead time in days (many-to-many link).';
COMMENT ON TABLE coupons IS 'Discount coupon codes with validity window and discount percentage.';
COMMENT ON TABLE orders IS 'Customer purchase orders. One row per order with date, status and shipping fee. Status decides whether an order counts as revenue.';
COMMENT ON TABLE order_items IS 'Line items of each order: product, quantity, unit price and line discount percent. Revenue is computed from this table.';
COMMENT ON TABLE order_coupons IS 'Coupons applied to orders (link between orders and coupons).';
COMMENT ON TABLE payments IS 'Payment attempts for orders with payment method (credit_card, upi, net_banking, cod, wallet), amount and status.';
COMMENT ON TABLE invoices IS 'Invoices issued for completed orders with due date and payment status (paid, overdue, unpaid).';
COMMENT ON TABLE warehouses IS 'Company warehouses with city, state and storage capacity.';
COMMENT ON TABLE shipments IS 'Shipping records for orders: carrier, warehouse dispatched from, shipped and delivered dates, delivery status.';
COMMENT ON TABLE returns IS 'Product returns raised against order line items, with reason, refund amount and return status.';
COMMENT ON TABLE inventory IS 'Current stock level of each product in each warehouse, with reorder level threshold.';
COMMENT ON TABLE stock_movements IS 'History of stock inbound, outbound and adjustment movements per product and warehouse.';
COMMENT ON TABLE purchase_orders IS 'Purchase orders placed with suppliers to restock a warehouse.';
COMMENT ON TABLE purchase_order_items IS 'Line items of purchase orders: product, quantity and unit cost.';
COMMENT ON TABLE product_price_history IS 'Log of product list price changes with old price, new price and change date.';
COMMENT ON TABLE reviews IS 'Customer product reviews with 1-5 star rating and free-text review.';
COMMENT ON TABLE wishlists IS 'Products customers saved to their wishlist.';
COMMENT ON TABLE web_sessions IS 'Website visit sessions with device type, traffic source and pages viewed. customer_id is NULL for anonymous visitors.';
COMMENT ON TABLE loyalty_transactions IS 'Loyalty points earned from orders or redeemed by customers.';
COMMENT ON TABLE marketing_campaigns IS 'Marketing campaigns with channel (email, sms, push, social), dates and budget.';
COMMENT ON TABLE campaign_customers IS 'Customers targeted by each campaign, with whether they clicked and whether they converted into a purchase.';
COMMENT ON TABLE departments IS 'Company departments (Sales, Customer Support, Engineering, Marketing, Finance, Operations) with location and budget.';
COMMENT ON TABLE employees IS 'Company employees with department, job title, hire date and reporting manager (self reference).';
COMMENT ON TABLE support_tickets IS 'Customer support tickets with category, priority, status, assigned support employee and created/resolved timestamps.';
COMMENT ON TABLE ticket_messages IS 'Conversation messages exchanged on support tickets by customers and support agents.';

COMMENT ON COLUMN orders.status IS 'Order lifecycle status: completed, pending or cancelled. Only completed orders count as revenue.';
COMMENT ON COLUMN orders.order_total IS 'Net item total after line discounts plus shipping_fee.';
COMMENT ON COLUMN order_items.discount_percent IS 'Line discount in percent (0-100) applied to unit_price.';
COMMENT ON COLUMN order_items.unit_price IS 'Price per unit at the time of purchase, before discount.';
COMMENT ON COLUMN customers.loyalty_tier IS 'Loyalty program tier: bronze, silver, gold or platinum.';
COMMENT ON COLUMN support_tickets.resolved_at IS 'NULL while the ticket is still open or in progress.';
COMMENT ON COLUMN shipments.delivered_date IS 'NULL while the shipment is still in transit.';
COMMENT ON COLUMN campaign_customers.converted IS 'TRUE if the customer purchased after this campaign message.';
