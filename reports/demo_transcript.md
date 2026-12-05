# CortexMem live demo (openai/gpt-oss-120b)

## 1. Learn from a conversation

> **user:** Hi! I'm vegetarian and I can't stand mushrooms. Can you suggest a quick lunch?
>
> **assistant:** Sure! Here are a few quick, tasty, mushroom‑free vegetarian lunches you can throw together in 10‑15 minutes:

---

### 1. Mediterranean Chickpea Wrap
**Ingredients** (serves 1)  
- 1 large whole‑wheat tortilla or flatbread  
- ½ cup canned chickpeas, rinsed & drained  
- 2 Tbsp hummus (any flavor)  
- Handful baby spinach or mixed greens  
- ¼ cup diced cucumber  
- ¼ cup halved cherry tomatoes  
- 2 Tbsp crumbled feta (optional)  
- A squeeze of lemon juice  
- Salt, pepper, and a pinch of dried oregano  

**How to assemble**  
1. Spread the hummus over the tortilla.  
2. Toss the chickpeas w
>
> *memories provided to assistant:* none

> **user:** Also I'm training for a 10k race in April. I always think in kilometres.
>
> **assistant:** Here’s a **quick, mushroom‑free vegetarian lunch** that also gives you the carbs, protein, and healthy fats you need to fuel your 10 km training runs. All the portion sizes are expressed in **kilometres‑friendly “kilocalorie” equivalents** so you can easily match them to the energy you’ll burn on a typical training day.

---

## 1. Power‑Packed Mediterranean Chick‑Bean Wrap  
*(≈ 550 kcal – roughly the energy you’d expend running 5 km at a moderate pace)*  

| Ingredient | Amount | Approx. kcal |
|------------|--------|--------------|
| Whole‑wheat tortilla (large) | 1 | 180 |
| Canned chickpe
>
> *memories provided to assistant:* none

*chat ended → learning:* `ok` ADD User is vegetarian; ADD User dislikes mushrooms; ADD User is training for a 10k race in April; ADD User prefers to think in kilometres

**Memories after chat 1** (4)
- `m_71a9289e1597` [preference] User is vegetarian
- `m_56838ff6965c` [preference] User dislikes mushrooms
- `m_d9dca2e7f2cb` [preference] User prefers to think in kilometres
- `m_10f673e15a2d` [project] User is training for a 10k race in April

## 2. Use memories in a new conversation

> **user:** Can you suggest a dinner recipe for tonight?
>
> **assistant:** Sure! Here’s a tasty, completely vegetarian dinner that avoids mushrooms and can be ready in about 45 minutes.

---

## **Mediterranean Chick‑Chick & Veggie Sheet‑Pan Bake**

### **Why you’ll love it**
- **Vegetarian & mushroom‑free** – packed with protein‑rich chickpeas and colorful veggies.  
- **One‑pan cleanup** – everything roasts together on a sheet pan.  
- **Big flavor** – thanks to a simple lemon‑herb‑garlic drizzle and a sprinkle of feta (optional).  
- **Customizable** – swap in any veggies you have on hand.

---

### **Ingredients (serves 2‑3)**

| Category | Amount | Notes |
|----
>
> *memories provided to assistant:* `m_71a9289e1597`, `m_56838ff6965c`

> **user:** What's the capital of Portugal?
>
> **assistant:** Lisbon is the capital of Portugal.
>
> *memories provided to assistant:* none

> **user:** What do you remember about me?
>
> **assistant:** Here's what I remember about you:
- User is vegetarian
- User dislikes mushrooms
- User prefers to think in kilometres
- User is training for a 10k race in April
>
> *memory action:* `show_memories`
>
> *memories provided to assistant:* none

## 3. Forget in chat (immediate)

> **user:** Forget that I'm training for a 10k.
>
> **assistant:** Got it—I'll no longer consider the 10 km race training detail in our conversation. If there's anything else you'd like me to keep in mind or forget, just let me know!
>
> *memory action:* `forget`
>
> *memories provided to assistant:* `m_d9dca2e7f2cb`

**Memories right after the forget** (3)
- `m_71a9289e1597` [preference] User is vegetarian
- `m_56838ff6965c` [preference] User dislikes mushrooms
- `m_d9dca2e7f2cb` [preference] User prefers to think in kilometres

## 4. Update a memory

> **user:** Oh and I went fully vegan last week.
>
> **assistant:** Thanks for letting me know! I’ll keep in mind that you’re now fully vegan. If you need any vegan recipes, product suggestions, or anything else, just ask.
>
> *memories provided to assistant:* `m_71a9289e1597`

**Memories after starting a new chat (vegan should have replaced vegetarian)** (3)
- `m_56838ff6965c` [preference] User dislikes mushrooms
- `m_d9dca2e7f2cb` [preference] User prefers to think in kilometres
- `m_71a9289e1597` [preference] User is vegan

## 5. Private chat: no read, no write

> **user:** Suggest a dinner recipe. Also, I live in Berlin.
>
> **assistant:** ### One‑Pan Mediterranean Chicken with Roasted Veggies  
*A flavorful, balanced dinner that’s quick to prep, uses ingredients you can easily find in Berlin markets, and cleans up with just one sheet pan.*

---

#### Why it fits Berlin life
- **Seasonal produce** – Berlin’s weekly farmers’ markets (e.g., Markthalle Neun, Winterfeldtmarkt) are stocked with fresh bell peppers, zucchini, cherry tomatoes, and herbs in the warmer months; in winter you can swap in root veggies like carrots or parsnips.
- **Convenient pantry staples** – Olive oil, canned tomatoes, and spices are available at any REWE,
>
> *memories provided to assistant:* none

*chat ended → learning:* `skipped` private or guest chat is never learned

## 6. No-save request mid-chat

> **user:** Please don't save anything from this chat. I just moved to Lisbon and I'm stressed.
>
> **assistant:** I understand—nothing from this conversation will be saved. Moving to a new city can be overwhelming, especially when it’s as vibrant and bustling as Lisbon. If you’d like, I can share some tips for easing the transition, suggest calming activities, or point you toward resources that might help you settle in. Just let me know what would be most helpful for you right now.
>
> *memory action:* `no_save`
>
> *memories provided to assistant:* none

*chat ended → learning:* `discarded` user asked not to save this chat

## 7. Guest on the account

> **user:** Hi, this is Sam, Alex's roommate, I'm using Alex's account. Any dinner ideas?
>
> **assistant:** Sure thing! Here are a few dinner ideas that are quick, tasty, and flexible enough to suit different tastes and dietary preferences:

---

### 1. **One‑Pan Lemon‑Garlic Chicken & Veggies**
**Why it’s great:** Minimal cleanup, bright flavors, and you can swap in whatever veggies you have on hand.  
**Ingredients** (serves 2–3):
- 2 chicken thighs or breasts (bone‑in, skin‑on for extra flavor)
- 1 lemon (zested & juiced)
- 3 cloves garlic, minced
- 1 tbsp olive oil
- 1 tsp dried oregano or thyme
- Salt & pepper
- 2 cups mixed veggies (e.g., broccoli florets, bell pepper strips, cherry tomatoes, 
>
> *memory action:* `guest`
>
> *memories provided to assistant:* none

*chat ended → learning:* `skipped` private or guest chat is never learned

**Final memories (no Berlin, Lisbon, 10k or guest data)** (3)
- `m_56838ff6965c` [preference] User dislikes mushrooms
- `m_d9dca2e7f2cb` [preference] User prefers to think in kilometres
- `m_71a9289e1597` [preference] User is vegan
