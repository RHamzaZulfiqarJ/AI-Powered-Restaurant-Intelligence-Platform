# Plate census: has food / empty in public datasets (Module 4.2, Step A)

2026-12-16T15:07:19+00:00; annotation files only, no images. A plate is *usable* if its short side is >= 5% of the image (Open Images) or >= 32 px (LVIS). Group boxes and drawings are left out.

Labels come from the boxes: **has food** = a food box on the plate; **empty** = no food box touches it, split by evidence (**verified**: the image is confirmed to contain no food; **food_boxed**: food is boxed elsewhere in the image; **none**: nothing known); **ambiguous** = food only partly overlaps, or a cup or drink stands on a plate without food (not used).

Plate boxes found: 30755; too small: 7212; group boxes or drawings: 659; usable plates whose type is completely boxed in the image: 21815.

## Usable plates per split

| Dataset | Split | has_food | empty/verified | empty/food_boxed | empty/none | ambiguous |
|---|---|---|---|---|---|---|
| lvis | train | 4161 | 0 | 1805 | 2205 | 731 |
| lvis | val | 823 | 0 | 345 | 345 | 135 |
| open_images | test | 225 | 63 | 54 | 343 | 96 |
| open_images | train | 2807 | 1172 | 1923 | 4543 | 899 |
| open_images | validation | 92 | 23 | 21 | 97 | 16 |

## Usable plates per plate type (all splits)

| Dataset | Type | has_food | empty/verified | empty/food_boxed | empty/none | ambiguous |
|---|---|---|---|---|---|---|
| lvis | bowl | 1241 | 0 | 903 | 1219 | 355 |
| lvis | dish | 179 | 0 | 119 | 69 | 38 |
| lvis | plate | 2132 | 0 | 836 | 846 | 331 |
| lvis | platter | 62 | 0 | 37 | 30 | 17 |
| lvis | tray | 1370 | 0 | 255 | 386 | 125 |
| open_images | Bowl | 665 | 550 | 584 | 1719 | 302 |
| open_images | Plate | 1349 | 445 | 854 | 1908 | 470 |
| open_images | Platter | 1100 | 253 | 557 | 1240 | 235 |
| open_images | Serving tray | 10 | 10 | 3 | 116 | 4 |

## Distinct images per label

| Dataset / label | Images |
|---|---|
| lvis|ambiguous | 658 |
| lvis|empty/food_boxed | 1117 |
| lvis|empty/none | 1233 |
| lvis|has_food | 3057 |
| open_images|ambiguous | 636 |
| open_images|empty/food_boxed | 783 |
| open_images|empty/none | 1844 |
| open_images|empty/verified | 376 |
| open_images|has_food | 1629 |

## open_images: classes used

- Plates: Plate, Platter, Bowl, Serving tray
- Food (76): Apple, Artichoke, Bagel, Baked goods, Banana, Bell pepper, Bread, Broccoli, Burrito, Cabbage, Cake, Candy, Cantaloupe, Carrot, Cheese, Common fig, Cookie, Crab, Croissant, Cucumber, Dairy Product, Dessert, Doughnut, Egg, Fast food, Food, French fries, Fruit, Garden Asparagus, Grape, Grapefruit, Guacamole, Hamburger, Honeycomb, Hot dog, Ice cream, Lemon (plant), Lobster, Mango, Milk, Muffin, Mushroom, Orange (fruit), Oyster, Pancake, Pasta, Pastry, Peach, Pear, Pineapple, Pizza, Pomegranate, Popcorn, Potato, Pretzel, Pumpkin, Radish, Salad, Sandwich, Seafood, Shellfish, Shrimp, Snack, Squash (Plant), Squid, Strawberry, Submarine sandwich, Sushi, Taco, Tart, Tomato, Vegetable, Waffle, Watermelon, Winter melon, Zucchini
- Images with plates: {'train': 3896, 'validation': 115, 'test': 398}

## lvis: classes used

- Plates: bowl, dish, plate, platter, tray
- Food (163): French_toast, Tabasco_sauce, apple, applesauce, apricot, artichoke, asparagus, avocado, bagel, baguet, banana, batter_(food), bean_curd, beef_(food), bell_pepper, birthday_cake, blackberry, blueberry, boiled_egg, bread, broccoli, brownie, brussels_sprouts, bubble_gum, bun, burrito, butter, cake, candy_bar, candy_cane, cantaloup, carrot, casserole, cauliflower, cayenne_(spice), celery, cherry, chickpea, chili_(vegetable), chocolate_bar, chocolate_cake, chocolate_mousse, clementine, coconut, coleslaw, condiment, cookie, cornbread, cornmeal, crabmeat, cracker, crape, crescent_roll, crisp_(potato_chip), crouton, cucumber, cupcake, date_(fruit), doughnut, eclair, edible_corn, eel, egg, egg_roll, egg_yolk, eggplant, escargot, fig_(fruit), fish_(food), fudge, garlic, gelatin, ginger, grape, green_bean, green_onion, grits, ham, hamburger, honey, hot_sauce, hummus, icecream, jam, jelly_bean, kiwi_fruit, lamb-chop, lasagna, legume, lemon, lettuce, lime, lollipop, mandarin_orange, mashed_potato, meatball, melon, mint_candy, muffin, mushroom, octopus_(food), omelet, onion, orange_(fruit), pancake, papaya, pastry, patty_(food), pea_(food), peach, peanut_butter, pear, pepper, persimmon, pickle, pie, pineapple, pita_(bread), pizza, popsicle, potato, prawn, pretzel, prune, pudding, pumpkin, quesadilla, quiche, radish, raspberry, rib_(food), salad, salami, salmon_(food), salsa, sandwich, sausage, sherbert, soup, sour_cream, soya_milk, squid_(food), steak_(food), stew, strawberry, string_cheese, sushi, sweet_potato, taco, tea_bag, toast_(food), tomato, tortilla, truffle_(chocolate), turkey_(food), turnip, vinegar, waffle, watermelon, wedding_cake, whipped_cream, yogurt, zucchini
- Images with plates: {'train': 4565, 'val': 849}
