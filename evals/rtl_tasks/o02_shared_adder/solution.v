module select_add (
    input  wire        sel,
    input  wire [15:0] a,
    input  wire [15:0] b,
    input  wire [15:0] c,
    output wire [15:0] y
);
    // One adder: choose the operand first, then add.
    wire [15:0] operand = sel ? b : c;

    assign y = a + operand;
endmodule
