# Fastora API & Route Documentation

**Base URL**: `http://127.0.0.1:8000`  
**Authentication**: Django Session Authentication (`SessionAuthentication`) and `BasicAuthentication`. Authenticated browser/JS requests include `X-CSRFToken`.

---

## Deferred v2 Modules (SRS Sections 2.1 & 9.2)

Per Fastora SRS Sections 2.1 and 9.2, **Memberships** and **Redis / Celery / Django Channels** are intentionally deferred as optional v2 modules. All v1 workflows—including stock reservation, delivery slot locking, batch pooling, pre-dispatch cancellation, and analytics reporting—execute synchronously inside PostgreSQL `transaction.atomic()` blocks.

---

## User Roles

| Role | `User.role` | Access Scope |
| :--- | :--- | :--- |
| Customer | `customer` | Storefront, cart, own addresses, own orders, pre-dispatch cancellation, online payment verification |
| Delivery Partner | `delivery_partner` | Assigned pooled batches (`my-batches`), express orders, delivery status updates, COD collection |
| Store Operator | `store_operator` | Dark-store inventory listing and stock/price updates |
| Dispatcher | `dispatcher` | Batch matching/release, express dispatch, refunds, analytics & metrics reports |
| Admin | `admin` | Same operational/reporting privileges as `dispatcher` (`is_dispatcher() == True`), plus Django Admin when `is_staff=True` |

---

## 1. Accounts & Addresses (`apps/accounts/`)

| Method | Endpoint | Auth / Role | Description |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/auth/register/` *(or `/accounts/api/register/`)* | `AllowAny` | Register a new customer, log in, and merge guest cart |
| `POST` | `/api/auth/login/` *(or `/accounts/api/login/`)* | `AllowAny` | Authenticate user, start session, and merge guest cart |
| `POST` | `/api/auth/logout/` *(or `/accounts/api/logout/`)* | `IsAuthenticated` | End current user session |
| `GET`, `PATCH`, `PUT` | `/api/auth/profile/` *(or `/accounts/api/profile/`)* | `IsAuthenticated` | Retrieve or update authenticated user profile |
| `GET`, `POST` | `/api/addresses/` *(or `/accounts/api/addresses/`)* | `IsAuthenticated` | List or create customer delivery addresses |
| `GET`, `PUT`, `PATCH`, `DELETE` | `/api/addresses/<id>/` | `IsAuthenticated` | Retrieve, update, or delete own address |
| `POST` | `/api/addresses/<id>/set-default/` | `IsAuthenticated` | Mark an address as default delivery address |

---

## 2. Products & Categories (`apps/products/`)

| Method | Endpoint | Auth / Role | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/categories/` | `AllowAny` | List active product categories |
| `GET` | `/api/categories/<slug>/` | `AllowAny` | Retrieve category details by slug |
| `POST`, `PUT`, `PATCH`, `DELETE` | `/api/categories/`, `/api/categories/<slug>/` | `is_staff` | Create, update, or delete categories |
| `GET` | `/api/products/` | `AllowAny` | List active products (`?search=`, `?q=`, `?category=`, `?in_stock=true`, `?include_inactive=true` for staff) |
| `GET` | `/api/products/<id>/` | `AllowAny` | Retrieve product detail with inventory/pricing snapshot |
| `POST`, `PUT`, `PATCH`, `DELETE` | `/api/products/`, `/api/products/<id>/` | `is_staff` | Create, update, or delete products |

---

## 3. Inventory (`apps/inventory/`)

| Method | Endpoint | Auth / Role | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/inventory/` | `store_operator`, `dispatcher`, `admin`, `is_staff` | List inventory records (`?status=`, `?location_id=`) |
| `GET` | `/api/inventory/<product_id>/` | `store_operator`, `dispatcher`, `admin`, `is_staff` | Retrieve stock and pricing for a product |
| `PATCH` | `/api/inventory/<product_id>/` | `store_operator`, `dispatcher`, `admin`, `is_staff` | Adjust `quantity_delta` and/or `price` atomically with `select_for_update()` |

---

## 4. Shopping Cart (`apps/carts/`)

Supports both anonymous guest sessions (`session_key`) and authenticated users.

| Method | Endpoint | Auth / Role | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/cart/` | `AllowAny` | Get current cart items, quantities, and subtotal |
| `DELETE` | `/api/cart/` | `AllowAny` | Clear all items from current cart |
| `POST` | `/api/cart/items/` | `AllowAny` | Add `{ "product_id", "quantity" }` to cart (`409 Conflict` on insufficient stock) |
| `PATCH` | `/api/cart/items/<id>/` | `AllowAny` | Update `{ "quantity" }`; `<= 0` removes item (`409 Conflict` on insufficient stock) |
| `DELETE` | `/api/cart/items/<id>/` | `AllowAny` | Remove specific item from cart |
| `POST` | `/api/cart/clear/` | `AllowAny` | Clear all items from current cart |

---

## 5. Orders & Pre-Dispatch Cancellation (`apps/orders/`)

| Method | Endpoint | Auth / Role | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/orders/` | `IsAuthenticated` | List customer's orders (or all orders for `dispatcher`/`is_staff`, optional `?status=`) |
| `POST` | `/api/orders/` | `IsAuthenticated` | Checkout from cart (`address_id` or `address`, `delivery_option`: `EXPRESS`/`SCHEDULED_POOLED`, `payment_method`: `COD`/`ONLINE`, `slot_id` when pooled) |
| `GET` | `/api/orders/<id>/` | `IsAuthenticated` | Order detail with items, slot details, payment status, and batch tracking (owner or `dispatcher`/`is_staff`) |
| `POST` | `/api/orders/<id>/cancel/` | `IsAuthenticated` | Cancel pre-dispatch order (`pending`, `confirmed`, `packing`, `ready_for_pickup`). Unlinks from `DRAFT` `DeliveryBatch` and re-sequences remaining stops; rejects with `400` if dispatched/delivered or if batch is already `RELEASED` (for customers); restores stock and slot capacity (re-opening `FULL` slots before cutoff); marks `SUCCESS` online payments `REFUND_PENDING` or fails `COD_PENDING`/`PENDING`. |

---

## 6. Payments (`apps/payment/`)

Mounted under both `/api/payment/` and `/api/payments/`.

| Method | Endpoint | Auth / Role | Description |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/payment/create/` | `IsAuthenticated` | Initialize gateway payment order for `{ "order_id" }` |
| `POST` | `/api/payment/verify/` | `IsAuthenticated` (owner or `is_staff`) | Verify online payment (`SUCCESS`/`FAILED`) and confirm `PENDING_PAYMENT` orders |
| `POST` | `/api/payment/webhook/` | `AllowAny` (HMAC-SHA256) | Gateway webhook verified against `PAYMENT_WEBHOOK_SECRET` via `X-Razorpay-Signature` / `X-Signature` |
| `POST` | `/api/payment/cod-collect/` | `IsAuthenticated` | Confirm COD cash collection for `{ "order_id" }` and mark `IN_TRANSIT` order `DELIVERED` |
| `POST` | `/api/payment/refund/` | `dispatcher`, `admin`, `is_staff` | Refund a `SUCCESS` or `REFUND_PENDING` payment (`403 Forbidden` for customers) |
| `GET` | `/api/payment/config/` | `AllowAny` | Return payment config and COD eligibility (`?zone_id=&subtotal=`) |

---

## 7. Delivery, Pooling & Operations (`apps/delivery/`)

### Customer & Rider Endpoints

| Method | Endpoint | Auth / Role | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/delivery/options/` | `AllowAny` | Compare Express vs Scheduled Pooled quotes (`?postal_code=&subtotal=`) |
| `GET` | `/api/delivery/slots/` | `AllowAny` | List open rolling delivery slots (`?zone_id=&date=YYYY-MM-DD`) |
| `POST` | `/api/delivery/fee-quote/` | `AllowAny` | Calculate delivery fee quote (`postal_code`, `subtotal`, `delivery_option`, `slot_id`) |
| `POST` | `/api/delivery/slot-reservations/` | `IsAuthenticated` | Atomically reserve 1 slot capacity (`400`/`409` if full or past cutoff) |
| `GET` | `/api/delivery/my-batches/` | `delivery_partner`, `is_staff` | List active batches assigned to authenticated rider |
| `PATCH` | `/api/delivery/orders/<id>/status/` | `delivery_partner`, `is_staff` | Update order delivery status (`PICKED_UP`, `DELIVERED`, `FAILED`); `FAILED` rolls back stock, slot, and payment |

### Dispatcher / Admin Operations Endpoints

*(Also accessible under `/api/delivery/admin/...`)*

| Method | Endpoint | Auth / Role | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/admin/delivery-batches/` | `dispatcher`, `admin`, `is_staff` | List delivery batches (`?status=&zone_id=&slot_id=`) |
| `POST` | `/api/admin/delivery-batches/run-matching/` | `dispatcher`, `admin`, `is_staff` | Pool eligible scheduled orders into `DRAFT` batches sorted via nearest-neighbor routing |
| `POST` | `/api/admin/delivery-batches/<id>/release/` | `dispatcher`, `admin`, `is_staff` | Assign `{ "delivery_partner_id" }` and release a `DRAFT` batch |
| `POST` | `/api/admin/express-orders/<id>/dispatch/` | `dispatcher`, `admin`, `is_staff` | Assign `{ "delivery_partner_id" }` directly to an `EXPRESS` order |
| `GET` | `/api/admin/reports/metrics/` | `dispatcher`, `admin`, `is_staff` | Legacy delivery metrics summary |

---

## 8. Analytics & Reporting (`apps/analytics/`)

| Method | Endpoint | Auth / Role | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/admin/reports/` | `dispatcher`, `admin`, `is_staff` | Returns aggregated KPIs (`?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD`): `total_orders`, `delivered_orders`, `cancelled_orders`, `failed_orders`, `cancellation_rate`, `pooled_order_rate`, `express_order_rate`, `average_orders_per_batch`, `total_batches_evaluated`, `total_revenue`, `total_delivery_fees_collected`, and `average_delivery_fee_per_order` (`overall`, `express`, `scheduled_pooled`). Returns `403 Forbidden` for customers/riders and `400 Bad Request` for invalid date params. |

---

## 9. Frontend HTML Routes

| Route | Template | Access |
| :--- | :--- | :--- |
| `/` | `index.html` | Public |
| `/category/<slug>/` *(plus `/beauty/`, `/electronics/`, `/gifting/`, `/kids/`, `/pharmacy/`, `/meat/`, `/fruits/`, `/Grocery/`)* | `products/category_products.html` | Public |
| `/product/<id>/` | `products/product_detail.html` | Public |
| `/search/` | `search.html` | Public |
| `/cart/` | `cart.html` | Public |
| `/checkout/` | `orders/checkout.html` | Authenticated |
| `/orders/` | `orders/order_history.html` | Authenticated |
| `/orders/<id>/` | `orders/order_detail.html` | Authenticated (owner) |
| `/profile/` | `accounts/profile.html` | Public / Authenticated |
| `/delivery/check/` | `delivery/check.html` | Public |
| `/delivery/rider/` | `delivery/rider_dashboard.html` | `delivery_partner`, `dispatcher`, `is_staff` |
| `/dispatcher/` | `delivery/dispatcher_dashboard.html` | `dispatcher`, `admin`, `is_staff` |
| `/accounts/login/`, `/accounts/register/`, `/accounts/logout/` | `accounts/*.html` | Public |
| `/admin/` | Django Admin | `is_staff` |
